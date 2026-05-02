(ns probe4
  "H10 audit — Round 2 robustness probes (F3, F5).

   The Round 1 red-team review (RED_TEAM_H10_BRIDGE.md) flagged two
   silent-acceptance behaviors that the original 12+12 probe set didn't
   directly cover:

   - F3: if `predicate_reads` is missing the `tid/op_idx` entry for a
     `pr` op, the bridge defaults the result-set to `[]`. Probe 9 in
     probe2.clj already touches this with a single-tx no-op case;
     this probe (f3-missing-pr-entry) builds a richer scenario with
     a real cross-tx anti-dependency that the missing entry suppresses.

   - F5: a tx with two INSERT ops on the same key is silently accepted
     by cp. Verify the bridge passes it through without rejection or
     translation error.

   Bridge's chosen disposition (see classify.clj cp-mops-for-tx
   docstring for the full rationale):
   - F3: bridge defaults to `[]` intentionally; harness-level validation
     is appropriate but not the bridge's job.
   - F5: bridge is a faithful translator; harness/skeleton layer is the
     right place to reject double-INSERT, not the bridge."
  (:require [clojure.data.json :as json]
            [elle-bridge.classify :as bridge]
            [elle.core :as elle-core]
            [elle.closed-predicate :as cp]
            [jepsen.history :as h])
  (:gen-class))

(def consistency-lattice
  [:strict-serializable :serializable :snapshot-isolation :read-committed])

(defn cp-classify [hist]
  (let [results (mapv (fn [m]
                        {:model m
                         :valid? (boolean
                                  (:valid?
                                   (cp/check {:consistency-models [m]
                                              :additional-graphs [elle-core/realtime-graph]}
                                             hist)))})
                      consistency-lattice)
        strongest (some (fn [r] (when (:valid? r) (:model r))) results)
        all (cp/check {:consistency-models consistency-lattice
                       :additional-graphs [elle-core/realtime-graph]}
                      hist)]
    {:strongest strongest
     :anomalies (vec (keys (:anomalies all)))}))

;; =====================================================================
;; Probe F3a: missing-pr-entry, with a real anti-dep that should fire
;; if the entry were correct.
;;
;; Setup: T0 writes k0=100 (real-time before T1). T1 pred-reads
;; eq,v,100. The hand-coded baseline supplies the result {} (empty
;; match — pred-read missed the version). The bridge's input has
;; predicate_reads={} so the bridge defaults the entry to [].
;;
;; Both routes should give the same verdict because [] = empty result
;; matches the hand-coded {}. The probe documents the silent default
;; produces the same outcome as an explicit empty list — i.e. the
;; default is *consistent*, just not validated.
;; =====================================================================
(defn probe-f3a-missing-pr-entry-consistent []
  (let [history-with    {"transactions"
                         [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                           "ops" [{"kind" "w" "key" 0 "value" 100}]}
                          {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                           "ops" [{"kind" "pr" "predicate" ["eq" "v" 100]}]}]
                         "predicate_reads" {"1/0" []}}
        history-without (assoc history-with "predicate_reads" {})
        with-result    (bridge/classify-cp history-with)
        without-result (bridge/classify-cp history-without)
        ;; Hand-coded with explicit empty result
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
                    {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:rp [:= 100] nil]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:rp [:= 100] {}]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "f3a-missing-pr-entry-consistent"
     :description "missing entry in predicate_reads silently defaults to []; bridge consistent with hand-coded explicit []"
     :with-explicit-empty   (some-> (:strongest with-result) str)
     :without-entry         (some-> (:strongest without-result) str)
     :hand-explicit-empty   (some-> (:strongest hand-result) str)
     :match? (= (:strongest with-result)
                (:strongest without-result)
                (:strongest hand-result))
     :anomalies-with    (mapv str (:all-anomalies with-result))
     :anomalies-without (mapv str (:all-anomalies without-result))
     :anomalies-hand    (mapv str (:anomalies hand-result))}))

;; =====================================================================
;; Probe F3b: stress the silent default with multiple missing keys.
;;
;; Two pr ops in two distinct txs, both keys missing from
;; predicate_reads. Verify the bridge defaults both to [], doesn't
;; throw, and produces a verdict consistent with explicit [].
;; =====================================================================
(defn probe-f3b-multi-missing []
  (let [history-with    {"transactions"
                         [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                           "ops" [{"kind" "pr" "predicate" ["all"]}]}
                          {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                           "ops" [{"kind" "pr" "predicate" ["all"]}]}]
                         "predicate_reads" {"0/0" [] "1/0" []}}
        history-without (assoc history-with "predicate_reads" {})
        with-result    (bridge/classify-cp history-with)
        without-result (bridge/classify-cp history-without)]
    {:probe "f3b-multi-missing"
     :description "multiple missing pr entries silently default to []"
     :with-explicit-empty (some-> (:strongest with-result) str)
     :without-entries     (some-> (:strongest without-result) str)
     :match? (= (:strongest with-result) (:strongest without-result))
     :anomalies-with    (mapv str (:all-anomalies with-result))
     :anomalies-without (mapv str (:all-anomalies without-result))}))

;; =====================================================================
;; Probe F5a: double-INSERT same key, same tx.
;;
;; Bridge passes both inserts through to cp, which silently accepts
;; (no anomaly, returns :strict-serializable). The bridge does not
;; reject. Verify hand-coded equivalent to confirm the bridge's
;; passthrough is faithful (rather than silently dropping one of the
;; two inserts).
;; =====================================================================
(defn probe-f5a-double-insert-same-key []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "insert" "key" 0 "value" 1}
                          {"kind" "insert" "key" 0 "value" 2}]}]
                 "predicate_reads" {}}
        bridge-result (bridge/classify-cp history)
        ;; Hand-coded: two :insert mops on :k0
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {}}
                    {:type :ok     :process -1 :f :init :value {}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:insert :k0 1] [:insert :k0 2]] :time 0}
                    {:type :ok     :process 0 :f :txn
                     :value [[:insert :k0 1] [:insert :k0 2]] :time 1}])
        hand-result (cp-classify hand-hist)]
    {:probe "f5a-double-insert-same-key"
     :description "double-INSERT same key, same tx: bridge passes through; cp silently accepts"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))
     :note "bridge faithful to cp's silent-accept; harness/skeleton layer is the correct place to reject this input shape"}))

;; =====================================================================
;; Probe F5b: double-INSERT same key, different tx — for contrast.
;;
;; This case *should* surface as an anomaly via cp's WW-conflict
;; detection (two inserters of the same key with no DELETE between
;; them). Verify the bridge correctly translates and cp catches it.
;; =====================================================================
(defn probe-f5b-double-insert-cross-tx []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "insert" "key" 0 "value" 1}]}
                  {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                   "ops" [{"kind" "insert" "key" 0 "value" 2}]}]
                 "predicate_reads" {}}
        bridge-result (bridge/classify-cp history)
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {}}
                    {:type :ok     :process -1 :f :init :value {}}
                    {:type :invoke :process 0 :f :txn :value [[:insert :k0 1]] :time 0}
                    {:type :ok     :process 0 :f :txn :value [[:insert :k0 1]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:insert :k0 2]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:insert :k0 2]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "f5b-double-insert-cross-tx"
     :description "two INSERT ops same key, different tx, no DELETE — should also be a constraint violation"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

(defn -main [& args]
  (let [results [(probe-f3a-missing-pr-entry-consistent)
                 (probe-f3b-multi-missing)
                 (probe-f5a-double-insert-same-key)
                 (probe-f5b-double-insert-cross-tx)]
        out-file (or (first args)
                     "scripts/h10_bridge_audit/probes4_results.json")]
    (spit out-file (json/write-str results))
    (println "wrote" out-file)
    (doseq [r results]
      (println (format "  %s: match=%s  bridge=%s  hand=%s"
                       (:probe r)
                       (:match? r)
                       (or (:bridge-strongest r)
                           (:without-entries r)
                           (:without-entry r)
                           (:without-explicit-empty r)
                           "n/a")
                       (or (:hand-strongest r)
                           (:with-explicit-empty r)
                           (:hand-explicit-empty r)
                           "n/a"))))))
