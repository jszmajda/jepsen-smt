(ns elle-bridge.classify
  "Red-team probe: try Elle's elle.closed-predicate checker on the team's
   phantom-read fixture, plus a point-read encoded variant against
   elle.rw-register, to see whether Elle natively handles predicate
   reads (or can with point-read sugar)."
  (:require [clojure.data.json :as json]
            [clojure.java.io :as io]
            [elle.core :as elle-core]
            [elle.rw-register :as rw]
            [elle.closed-predicate :as cp]
            [jepsen.history :as h])
  (:gen-class))

;; ---- Probe 1: phantom-read fixture in elle.closed-predicate format ----
;;
;; The team's PHANTOM_READ fixture (as in fixtures/textbook_anomalies.py):
;;   T1: predicate-read 'v != 0'  (sees nothing initially)
;;   T2: write k=1 v=100
;;   T1: predicate-read 'v != 0' again  (now sees k=1 -> 100)
;;
;; In closed-predicate land we:
;;   - use a single key (the phantom condition is "did a new matching
;;     row appear?"). We model it as 2 keys, both starting at 0
;;     (init), then T2 writes k=1 to 100. With predicate [:= 0]
;;     (matches both initially), T1's first read sees both at 0; T2
;;     overwrites k=1 with a value that no longer matches; the second
;;     read of T1 only sees k=0 = 0.
;;   - That is the classical phantom: T1's predicate read changes
;;     because of T2's write between T1's two reads.
;;
;; closed-predicate uses :true / [:= v] / [:mod m t] predicates. Our
;; project's predicate is "v != 0". That maps onto closed-predicate
;; only awkwardly (no :neq, but [:= 0] is its complement). The semantic
;; check is the same: did a write change the matching set between the
;; two predicate reads?

(defn phantom-history-cp
  "A history in elle.closed-predicate's expected format that mirrors
   the PHANTOM_READ fixture. Init creates k=0,k=1 both at 0. T1 reads
   predicate [:= 0] (matches both, so observes both). T2 writes k=1 to
   100. T1 reads predicate [:= 0] again (now only matches k=0)."
  []
  [{:type :invoke :process 0 :f :init :value {0 0, 1 0} :index 0}
   {:type :ok     :process 0 :f :init :value {0 0, 1 0} :index 1}
   ;; T1 begin
   {:type :invoke :process 1 :f :txn
    :value [[:rp [:= 0] nil]] :index 2}
   {:type :ok     :process 1 :f :txn
    :value [[:rp [:= 0] {0 0, 1 0}]] :index 3}
   ;; T2 begin/commit -- writes k=1 -> 100
   {:type :invoke :process 2 :f :txn
    :value [[:w 1 100]] :index 4}
   {:type :ok     :process 2 :f :txn
    :value [[:w 1 100]] :index 5}
   ;; T1 second predicate read - sees only k=0
   {:type :invoke :process 1 :f :txn
    :value [[:rp [:= 0] nil]] :index 6}
   {:type :ok     :process 1 :f :txn
    :value [[:rp [:= 0] {0 0}]] :index 7}])

(defn phantom-history-cp-single-tx
  "Closer to the team's fixture: T1 does both predicate reads inside
   one transaction. closed-predicate's design is that each :rp is a
   separate vset within whatever txn it's in."
  []
  [{:type :invoke :process 0 :f :init :value {0 0, 1 0} :index 0}
   {:type :ok     :process 0 :f :init :value {0 0, 1 0} :index 1}
   ;; T1 begin: rp, then later second rp
   {:type :invoke :process 1 :f :txn
    :value [[:rp [:= 0] nil] [:rp [:= 0] nil]] :index 2}
   ;; T2 (concurrent) writes k=1 -> 100
   {:type :invoke :process 2 :f :txn
    :value [[:w 1 100]] :index 3}
   {:type :ok     :process 2 :f :txn
    :value [[:w 1 100]] :index 4}
   ;; T1 commits, observed first rp = both, second rp = only k=0
   {:type :ok     :process 1 :f :txn
    :value [[:rp [:= 0] {0 0, 1 0}] [:rp [:= 0] {0 0}]] :index 5}])

;; ---- Probe 2: point-read encoding against elle.rw-register ----
;;
;; Encode the phantom predicate read as point-reads of every key:
;;   T1: r k=0, r k=1   (both nil initially)
;;   T2: w k=1 = 100
;;   T1: r k=0, r k=1   (k=1 should be 100 if we read after T2)
;;
;; Standard rw-register-checker only sees key-level dependencies. The
;; "phantom" semantics come from "did I see a new row that matched the
;; predicate?" -- but in point-read form it's just "I saw a different
;; value for k=1". rw-register has no notion of internal-consistency
;; for repeated reads of the same key in one txn, that's
;; :repeatable-read; let's see what it says.

(defn phantom-history-points
  "Point-read encoding of phantom-read against rw-register."
  []
  ;; Use the bridge's keyword-key convention.
  [{:type :invoke :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]] :time 0}
   ;; T2 writes k1=100, completes.
   {:type :invoke :process 2 :f :txn
    :value [[:w :k1 100]] :time 1}
   {:type :ok     :process 2 :f :txn
    :value [[:w :k1 100]] :time 2}
   ;; T1's second predicate read (re-encoded as point reads of all keys),
   ;; sees k1=100 now.
   ;; T1 commits, observing first read (both nil) and second read
   ;; (k0 nil, k1=100).
   {:type :ok :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 100]]
    :time 3}])

;; The above encoding is awkward because rw-register expects matched
;; invoke/return pairs with the *same* mop list. Let me build it
;; properly: T1 has 4 ops in invoke (all reads), 4 in return with
;; observed values.

(defn phantom-history-points-v2
  []
  [;; T1 begin: 4 reads (predicate read 1 -> point reads of k0,k1;
   ;;                    predicate read 2 -> point reads of k0,k1).
   {:type :invoke :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 nil]]
    :time 0}
   ;; T2 begin/commit: writes k1 = 100, in between T1's two predicate reads
   {:type :invoke :process 2 :f :txn
    :value [[:w :k1 100]] :time 1}
   {:type :ok     :process 2 :f :txn
    :value [[:w :k1 100]] :time 2}
   ;; T1 commit: first read sees nils, second read sees k1=100
   {:type :ok :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 100]]
    :time 3}])

(defn phantom-history-points-v4
  "Phantom-as-point-reads, but with an init txn (T0) that writes both
   keys to a non-nil base value, so internal-cases will treat repeated
   reads as constraining."
  []
  [;; T0 init: writes k0=0, k1=0 (so non-nil baseline)
   {:type :invoke :process 0 :f :txn
    :value [[:w :k0 0] [:w :k1 0]] :time -1 :index 0}
   {:type :ok     :process 0 :f :txn
    :value [[:w :k0 0] [:w :k1 0]] :time 0 :index 1}
   ;; T1 begin: 4 reads (predicate read 1 -> point reads of k0,k1;
   ;;                    predicate read 2 -> point reads of k0,k1).
   {:type :invoke :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 nil]]
    :time 1 :index 2}
   ;; T2 begin/commit: writes k1 = 100, in between T1's two predicate reads
   {:type :invoke :process 2 :f :txn
    :value [[:w :k1 100]] :time 2 :index 3}
   {:type :ok     :process 2 :f :txn
    :value [[:w :k1 100]] :time 3 :index 4}
   ;; T1 commit: first read sees 0,0; second read sees k0=0, k1=100
   {:type :ok :process 1 :f :txn
    :value [[:r :k0 0] [:r :k1 0]
            [:r :k0 0] [:r :k1 100]]
    :time 4 :index 5}])

(defn phantom-insert-points
  "TRUE phantom: a row that didn't exist when T1 started its first
   predicate read appears for the second one. T1's point-read
   encoding ought to read all keys *that exist*, but how does T1
   know which keys to point-read for keys that didn't exist when it
   began? In SQL, this is the canonical phantom: SELECT * WHERE
   <pred> in T1, INSERT new matching row in T2, T1 re-reads.
   Encoding: T1 reads only k0 (the only key it knows about) on the
   first read; T2 inserts k1; T1's second read includes k1=100. But
   in rw-register, T1 only sees k0 on first read and k1 on second
   read -- no point read of k1 in the *first* read. So
   internal-cases doesn't flag (different keys, no contradiction).
   This is the harder phantom that the predicate-aware checker
   uniquely catches."
  []
  [;; T0 init: writes k0=0 only (k1 doesn't exist yet)
   {:type :invoke :process 0 :f :txn
    :value [[:w :k0 0]] :time -1 :index 0}
   {:type :ok     :process 0 :f :txn
    :value [[:w :k0 0]] :time 0 :index 1}
   ;; T1 first predicate read in point-read form: only sees k0 (no k1
   ;; exists yet). Second predicate read in point-read form: sees k0
   ;; AND k1.
   {:type :invoke :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k0 nil] [:r :k1 nil]]
    :time 1 :index 2}
   ;; T2 inserts k1 = 100
   {:type :invoke :process 2 :f :txn
    :value [[:w :k1 100]] :time 2 :index 3}
   {:type :ok     :process 2 :f :txn
    :value [[:w :k1 100]] :time 3 :index 4}
   ;; T1 commits: first read saw k0=0 (only); second read saw k0=0,
   ;; k1=100.
   {:type :ok :process 1 :f :txn
    :value [[:r :k0 0] [:r :k0 0] [:r :k1 100]]
    :time 4 :index 5}])

(defn phantom-history-points-v3
  "Even closer to the team's PHANTOM_READ fixture in point-read form.
   T1's invoke list mirrors return list (Elle expects this).
   T1: read k0=nil, k1=nil, then later k0=nil, k1=100 (after T2 wrote)
   T2: w k1=100"
  []
  ;; Standard Elle pattern: invoke and return must have matching mop
  ;; lists; reads are nil on invoke and observed on return.
  [{:type :invoke :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 nil]]
    :time 0 :index 0}
   {:type :invoke :process 2 :f :txn
    :value [[:w :k1 100]] :time 1 :index 1}
   {:type :ok     :process 2 :f :txn
    :value [[:w :k1 100]] :time 2 :index 2}
   {:type :ok :process 1 :f :txn
    :value [[:r :k0 nil] [:r :k1 nil]
            [:r :k0 nil] [:r :k1 100]]
    :time 3 :index 3}])

(defn -main [& args]
  (let [mode (or (first args) "all")]
    (println "=== probe mode:" mode "===")
    (when (#{"all" "cp" "cp-single"} mode)
      (println "\n-- elle.closed-predicate, separate-tx phantom --")
      (try
        (let [hist (h/history (phantom-history-cp))
              result (cp/check {:consistency-models [:strict-serializable
                                                     :serializable
                                                     :snapshot-isolation
                                                     :read-committed]}
                                hist)]
          (println "valid?" (:valid? result))
          (println "anomaly-types:" (keys (:anomalies result)))
          (println "full result keys:" (keys result))
          (println "result:" (pr-str (select-keys result [:valid? :anomaly-types
                                                          :not :also-not]))))
        (catch Throwable t
          (println "ERROR (cp separate-tx):" (.getMessage t))
          (.printStackTrace t))))
    (when (#{"all" "cp-single"} mode)
      (println "\n-- elle.closed-predicate, single-tx phantom --")
      (try
        (let [hist (h/history (phantom-history-cp-single-tx))
              result (cp/check {:consistency-models [:strict-serializable
                                                     :serializable
                                                     :snapshot-isolation
                                                     :read-committed]}
                                hist)]
          (println "valid?" (:valid? result))
          (println "anomaly-types:" (keys (:anomalies result)))
          (println "result:" (pr-str (select-keys result [:valid? :anomaly-types
                                                          :not :also-not]))))
        (catch Throwable t
          (println "ERROR (cp single-tx):" (.getMessage t))
          (.printStackTrace t))))
    (when (#{"all" "points"} mode)
      (println "\n-- elle.rw-register, point-read encoded phantom (v3) --")
      (try
        (let [hist (h/history (phantom-history-points-v3))
              result (rw/check {:consistency-models [:strict-serializable
                                                     :serializable
                                                     :snapshot-isolation
                                                     :read-committed
                                                     :repeatable-read]
                                :sequential-keys? true
                                :wfr-keys? true
                                :additional-graphs [elle-core/realtime-graph]}
                                hist)]
          (println "valid?" (:valid? result))
          (println "anomaly-types:" (keys (:anomalies result)))
          (println "full result:" (pr-str result)))
        (catch Throwable t
          (println "ERROR (rw points):" (.getMessage t))
          (.printStackTrace t))))
    (when (#{"all" "internal"} mode)
      (println "\n-- direct internal-cases probe (v3, all-nil) --")
      (try
        (let [hist (h/history (phantom-history-points-v3))
              cs   (rw/internal-cases hist)]
          (println "internal-cases v3:" (pr-str cs)))
        (catch Throwable t
          (println "ERROR (internal):" (.getMessage t))))
      (println "\n-- direct internal-cases probe (v4, with init) --")
      (try
        (let [hist (h/history (phantom-history-points-v4))
              cs   (rw/internal-cases hist)]
          (println "internal-cases v4:" (pr-str cs)))
        (catch Throwable t (println "ERROR:" (.getMessage t))))
      (println "\n-- TRUE-phantom (insert) point-encoded: rw-register --")
      (try
        (let [hist (h/history (phantom-insert-points))
              cs   (rw/internal-cases hist)
              result (rw/check {:consistency-models [:strict-serializable
                                                     :serializable
                                                     :snapshot-isolation
                                                     :repeatable-read
                                                     :read-committed]
                                :sequential-keys? true
                                :wfr-keys? true
                                :additional-graphs [elle-core/realtime-graph]}
                                hist)]
          (println "internal-cases:" (pr-str cs))
          (println "valid?" (:valid? result))
          (println "anomalies:" (pr-str (keys (:anomalies result))))
          (println "result:" (pr-str result)))
        (catch Throwable t (println "ERROR:" (.getMessage t)))))
    (when (#{"all" "internal-x"} mode)
      (println "\n-- v4 full check: SI/SER/RR/RC --")
      (try
        (let [hist (h/history (phantom-history-points-v4))
              result (rw/check {:consistency-models [:strict-serializable
                                                     :serializable
                                                     :snapshot-isolation
                                                     :repeatable-read
                                                     :read-committed]
                                :sequential-keys? true
                                :wfr-keys? true
                                :additional-graphs [elle-core/realtime-graph]}
                                hist)]
          (println "v4 valid?" (:valid? result))
          (println "v4 anomalies:" (pr-str (keys (:anomalies result))))
          (println "v4 result:" (pr-str result)))
        (catch Throwable t (println "ERROR:" (.getMessage t)))))
    (when (#{"all" "points-rr"} mode)
      (println "\n-- rw-register: phantom checked against repeatable-read --")
      (try
        (let [hist (h/history (phantom-history-points-v3))
              result (rw/check {:consistency-models [:repeatable-read]
                                :sequential-keys? true
                                :wfr-keys? true
                                :additional-graphs [elle-core/realtime-graph]}
                                hist)]
          (println "valid?" (:valid? result))
          (println "full result:" (pr-str result)))
        (catch Throwable t (println "ERROR:" (.getMessage t)))))))
