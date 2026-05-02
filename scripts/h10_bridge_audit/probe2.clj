(ns probe2
  "H10 audit — additional adversarial probes.

   Probes:
   6. Aborted-tx with predicate read: bridge encodes the abort op as a
      filtered-out (it's not 'r','w','insert','delete','pr'); the abort
      kind never appears in cp-mops-for-tx because of `(remove #(= 'abort'))`.
      But the *transaction* is marked :fail. Verify hand-coded equivalent.
   7. concurrent-INSERT-both-saw-empty case 8: bridge sees overlapping
      start_ns/commit_ns and reorders by :time. Confirm hand-coded matches.
   8. Predicate read in same tx as insert (RYOW where own insert should
      match the predicate). The case-44 from boundary corpus is RC-only
      RYOW; we want to check whether closed-predicate's verdict is
      reliably reflected by the bridge."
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
;; Probe 6: aborted predicate reader
;;
;; What does the bridge do with `kind=abort`? Reading classify.clj:
;; cp-mops-for-tx removes ops where kind='abort' before processing.
;; The tx is then marked :fail because tx aborted=true. Hand verify.
;; =====================================================================
(defn probe-6-aborted-tx []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" true "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "pr" "predicate" ["all"]}
                          {"kind" "abort"}]}
                  {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                   "ops" [{"kind" "w" "key" 0 "value" 100}]}]
                 "predicate_reads" {"0/0" [[0 0] [1 0]]}}
        bridge-result (bridge/classify-cp history)
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
                    {:type :invoke :process 0 :f :txn :value [[:rp :true nil]] :time 0}
                    ;; aborted: type :fail
                    {:type :fail   :process 0 :f :txn :value [[:rp :true {:k0 0 :k1 0}]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "aborted-tx"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 7: concurrent-INSERT both-saw-empty WW conflict.
;;
;; Two txs both pred-read empty universe and INSERT key 0 with different
;; values. Tests the bridge's translation of concurrent INSERTs and
;; whether the WW-conflict mechanism in cp catches it.
;; =====================================================================
(defn probe-7-concurrent-insert []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 3
                   "ops" [{"kind" "pr" "predicate" ["all"]}
                          {"kind" "insert" "key" 0 "value" 100}]}
                  {"tid" 1 "aborted" false "start_ns" 1 "commit_ns" 2
                   "ops" [{"kind" "pr" "predicate" ["all"]}
                          {"kind" "insert" "key" 0 "value" 200}]}]
                 "predicate_reads" {"0/0" [] "1/0" []}}
        bridge-result (bridge/classify-cp history)
        ;; Hand-coded: init empty, T0 and T1 overlap; T1 commits first
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {}}
                    {:type :ok     :process -1 :f :init :value {}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:rp :true nil] [:insert :k0 100]] :time 0}
                    {:type :invoke :process 1 :f :txn
                     :value [[:rp :true nil] [:insert :k0 200]] :time 1}
                    {:type :ok     :process 1 :f :txn
                     :value [[:rp :true {}] [:insert :k0 200]] :time 2}
                    {:type :ok     :process 0 :f :txn
                     :value [[:rp :true {}] [:insert :k0 100]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "concurrent-insert"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 8: predicate-eq match against own-INSERT (RYOW).
;;
;; T0 inserts (0,5) and pred-reads eq,v,5. The result is empty (RYOW
;; violation under any L). Verify both routes.
;; =====================================================================
(defn probe-8-ryow-pred-violation []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "insert" "key" 0 "value" 5}
                          {"kind" "pr" "predicate" ["eq" "v" 5]}]}]
                 "predicate_reads" {"0/1" []}}
        bridge-result (bridge/classify-cp history)
        ;; Hand: key 0 inserted, init empty. RYOW: pred sees empty = anomaly
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {}}
                    {:type :ok     :process -1 :f :init :value {}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:insert :k0 5] [:rp [:= 5] nil]] :time 0}
                    {:type :ok     :process 0 :f :txn
                     :value [[:insert :k0 5] [:rp [:= 5] {}]] :time 1}])
        hand-result (cp-classify hand-hist)]
    {:probe "ryow-pred-violation"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 9: missing predicate_reads entry — what does the bridge do?
;;
;; If `predicate_reads` doesn't have a `tid/j` key, cp-mops-for-tx
;; defaults to []. Verify this matches a hand-coded empty-result-set.
;; =====================================================================
(defn probe-9-missing-pred-result []
  (let [history-with    {"transactions"
                         [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                           "ops" [{"kind" "pr" "predicate" ["all"]}]}]
                         "predicate_reads" {"0/0" []}}
        history-without {"transactions"
                         [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                           "ops" [{"kind" "pr" "predicate" ["all"]}]}]
                         "predicate_reads" {}}
        with-result    (bridge/classify-cp history-with)
        without-result (bridge/classify-cp history-without)]
    {:probe "missing-pred-result"
     :with-strongest    (some-> (:strongest with-result) str)
     :without-strongest (some-> (:strongest without-result) str)
     :match? (= (:strongest with-result) (:strongest without-result))}))

(defn -main [& args]
  (let [results [(probe-6-aborted-tx)
                 (probe-7-concurrent-insert)
                 (probe-8-ryow-pred-violation)
                 (probe-9-missing-pred-result)]
        out-file (or (first args)
                     "scripts/h10_bridge_audit/probes2_results.json")]
    (spit out-file (json/write-str results))
    (println "wrote" out-file)
    (doseq [r results]
      (println (format "  %s: %s" (:probe r) (pr-str r))))))
