(ns probe3
  "H10 audit — time/ordering probes.

   The 2026-04-26 bridge fix was about preserving real-time. Verify
   that the bridge currently passes :time correctly, and that swapping
   start_ns/commit_ns on overlapping txs alters the verdict correctly.

   Probes:
   10. Time-strip baseline: drop start_ns and commit_ns; verify the
       bridge falls back to BEGIN-all-then-COMMIT-all (no time keys)
       and that the verdict matches a hand-coded history with no times.
   11. Time-swap: take case 12 (pred-read missing-row real-time T0<T1)
       and reverse the times so T1<T0; verify both routes report
       :strict-serializable instead of :serializable.
   12. Real-time chain: verify that on case 11 (4-tx chain) the
       sort-by-:time orders the 8 ops in the right way."
  (:require [clojure.data.json :as json]
            [elle-bridge.classify :as bridge]
            [elle.core :as elle-core]
            [elle.closed-predicate :as cp]
            [jepsen.history :as h])
  (:gen-class))

(def consistency-lattice
  [:strict-serializable :serializable :snapshot-isolation :read-committed])

(defn cp-classify-with [opts hist]
  (let [results (mapv (fn [m]
                        {:model m
                         :valid? (boolean
                                  (:valid?
                                   (cp/check (assoc opts :consistency-models [m])
                                             hist)))})
                      consistency-lattice)
        strongest (some (fn [r] (when (:valid? r) (:model r))) results)
        all (cp/check (assoc opts :consistency-models consistency-lattice) hist)]
    {:strongest strongest
     :anomalies (vec (keys (:anomalies all)))}))

(defn cp-classify [hist]
  (cp-classify-with {:additional-graphs [elle-core/realtime-graph]} hist))

;; =====================================================================
;; Probe 10: time-strip baseline
;; Bridge: history->elle falls back to invokes-then-completions when
;; not every op has :time. Verify hand-coded same-shape gives same answer.
;; =====================================================================
(defn probe-10-time-strip []
  ;; pred-read missing-row with no times — should be :serializable not strict
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false
                   "ops" [{"kind" "w" "key" 0 "value" 100}]}
                  {"tid" 1 "aborted" false
                   "ops" [{"kind" "pr" "predicate" ["eq" "v" 100]}]}]
                 "predicate_reads" {"1/0" []}}
        bridge-result (bridge/classify-cp history)
        ;; Hand: no :time on ops, ordering = invoke0,invoke1,ok0,ok1
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn :value [[:w :k0 100]]}
                    {:type :ok     :process 0 :f :txn :value [[:w :k0 100]]}
                    {:type :invoke :process 1 :f :txn :value [[:rp [:= 100] nil]]}
                    {:type :ok     :process 1 :f :txn :value [[:rp [:= 100] {}]]}])
        hand-result (cp-classify hand-hist)]
    {:probe "time-strip"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 11: reverse-time
;; Same case as 12 above but reversing times so T1 < T0 in real-time.
;; Should now allow strict-ser since the order T1, T0 explains the read.
;; =====================================================================
(defn probe-11-reverse-time []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 4 "commit_ns" 5
                   "ops" [{"kind" "w" "key" 0 "value" 100}]}
                  {"tid" 1 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "pr" "predicate" ["eq" "v" 100]}]}]
                 "predicate_reads" {"1/0" []}}
        bridge-result (bridge/classify-cp history)
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 1 :f :txn
                     :value [[:rp [:= 100] nil]] :time 0}
                    {:type :ok     :process 1 :f :txn
                     :value [[:rp [:= 100] {}]] :time 1}
                    {:type :invoke :process 0 :f :txn
                     :value [[:w :k0 100]] :time 4}
                    {:type :ok     :process 0 :f :txn
                     :value [[:w :k0 100]] :time 5}])
        hand-result (cp-classify hand-hist)]
    {:probe "reverse-time"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 12: 4-tx real-time chain
;; INSERT-DELETE-INSERT-NULL with sequential times. Bridge sort-by-:time
;; should produce same op ordering as hand-coded.
;; =====================================================================
(defn probe-12-rt-chain []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "insert" "key" 0 "value" 1}]}
                  {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                   "ops" [{"kind" "delete" "key" 0}]}
                  {"tid" 2 "aborted" false "start_ns" 4 "commit_ns" 5
                   "ops" [{"kind" "insert" "key" 0 "value" 5}]}
                  {"tid" 3 "aborted" false "start_ns" 6 "commit_ns" 7
                   "ops" [{"kind" "r" "key" 0 "observed" nil}]}]
                 "predicate_reads" {}}
        bridge-result (bridge/classify-cp history)
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {}}
                    {:type :ok     :process -1 :f :init :value {}}
                    {:type :invoke :process 0 :f :txn :value [[:insert :k0 1]] :time 0}
                    {:type :ok     :process 0 :f :txn :value [[:insert :k0 1]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:delete :k0]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:delete :k0]] :time 3}
                    {:type :invoke :process 2 :f :txn :value [[:insert :k0 5]] :time 4}
                    {:type :ok     :process 2 :f :txn :value [[:insert :k0 5]] :time 5}
                    {:type :invoke :process 3 :f :txn :value [[:r :k0 nil]] :time 6}
                    {:type :ok     :process 3 :f :txn :value [[:r :k0 nil]] :time 7}])
        hand-result (cp-classify hand-hist)]
    {:probe "rt-chain"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

(defn -main [& args]
  (let [results [(probe-10-time-strip)
                 (probe-11-reverse-time)
                 (probe-12-rt-chain)]
        out-file (or (first args)
                     "scripts/h10_bridge_audit/probes3_results.json")]
    (spit out-file (json/write-str results))
    (println "wrote" out-file)
    (doseq [r results]
      (println (format "  %s: %s" (:probe r) (pr-str r))))))
