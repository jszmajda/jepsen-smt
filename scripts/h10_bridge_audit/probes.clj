(ns probes
  "H10 audit — adversarial probes targeting bridge translation choices.

   Each probe takes a JSON history (the input the bridge gets fed), runs
   the bridge's translation logic on it, and also runs a hand-coded
   parallel Clojure history that an Elle user might write. Reports any
   divergence in verdict or anomaly type.

   Probes:
   1. Predicate canonicalization: zero-width `range` ≡ `[:= N]`?
   2. Singleton `in_set` ≡ `[:= N]`?
   3. Init-key inference: bridge auto-builds init from n_keys; verify
      this matches a hand-coded init.
   4. Same-tx duplicate-predicate routing: two `pr` ops with the same
      predicate, distinct result-sets — does the bridge preserve order?"
  (:require [clojure.data.json :as json]
            [clojure.java.io :as io]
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
;; Probe 1: zero-width range canonicalization
;;
;; Bridge translates ['range', 'v', N, N] -> [:= N]. Verify the bridge's
;; output equals what we get if we feed Elle [:= N] directly.
;; =====================================================================
(defn probe-1-range-canonical []
  (let [;; History 1: predicate is ['range','v',5,5]
        history-range {"transactions"
                       [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                         "ops" [{"kind" "pr" "predicate" ["range" "v" 5 5]}]}
                        {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                         "ops" [{"kind" "w" "key" 0 "value" 5}]}]
                       "predicate_reads" {"0/0" []}}
        ;; History 2: predicate is ['eq','v',5]
        history-eq    (-> history-range
                          (update-in ["transactions" 0 "ops" 0 "predicate"]
                                     (constantly ["eq" "v" 5])))
        cp-range (bridge/classify-cp history-range)
        cp-eq    (bridge/classify-cp history-eq)]
    {:probe "range-canonical"
     :range-supported? (:supported cp-range)
     :eq-supported?    (:supported cp-eq)
     :range-strongest  (some-> (:strongest cp-range) str)
     :eq-strongest     (some-> (:strongest cp-eq) str)
     :match? (= (:strongest cp-range) (:strongest cp-eq))}))

;; =====================================================================
;; Probe 2: singleton in_set canonicalization
;; =====================================================================
(defn probe-2-in_set-singleton []
  (let [history-in_set {"transactions"
                        [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                          "ops" [{"kind" "pr" "predicate" ["in_set" "v" [7]]}]}
                         {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                          "ops" [{"kind" "w" "key" 0 "value" 7}]}]
                        "predicate_reads" {"0/0" []}}
        history-eq     (-> history-in_set
                           (update-in ["transactions" 0 "ops" 0 "predicate"]
                                      (constantly ["eq" "v" 7])))
        cp-set (bridge/classify-cp history-in_set)
        cp-eq  (bridge/classify-cp history-eq)]
    {:probe "in_set-singleton-canonical"
     :set-supported? (:supported cp-set)
     :eq-supported?  (:supported cp-eq)
     :set-strongest  (some-> (:strongest cp-set) str)
     :eq-strongest   (some-> (:strongest cp-eq) str)
     :match? (= (:strongest cp-set) (:strongest cp-eq))}))

;; =====================================================================
;; Probe 3: init-key inference vs hand-coded init.
;;
;; Bridge auto-builds init from `max key referenced` and removes
;; INSERT-touched keys. An equivalent hand-coded history that explicitly
;; lists the universe should yield the same verdict.
;; =====================================================================
(defn probe-3-init-inference []
  (let [;; Bridge input: 2 keys (0,1), key 1 is INSERTed, key 0 initial
        history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 1
                   "ops" [{"kind" "pr" "predicate" ["all"]}
                          {"kind" "pr" "predicate" ["all"]}]}
                  {"tid" 1 "aborted" false "start_ns" 2 "commit_ns" 3
                   "ops" [{"kind" "insert" "key" 1 "value" 100}]}]
                 "predicate_reads" {"0/0" [[0 0]] "0/1" [[0 0] [1 100]]}}
        bridge-result (bridge/classify-cp history)

        ;; Equivalent hand-coded: init has only :k0, key 1 is unborn
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:rp :true nil] [:rp :true nil]] :time 0}
                    {:type :ok     :process 0 :f :txn
                     :value [[:rp :true {:k0 0}] [:rp :true {:k0 0 :k1 100}]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:insert :k1 100]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:insert :k1 100]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "init-inference"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 4: duplicate-predicate routing.
;;
;; Two `pr` ops with same predicate at j=0,1; result sets differ. Bridge
;; uses tid/j as routing key. Verify hand-coded pair-of-different-rps
;; produces the same verdict.
;; =====================================================================
(defn probe-4-duplicate-pred-routing []
  (let [history {"transactions"
                 [{"tid" 0 "aborted" false "start_ns" 0 "commit_ns" 3
                   "ops" [{"kind" "pr" "predicate" ["all"]}
                          {"kind" "pr" "predicate" ["all"]}]}
                  {"tid" 1 "aborted" false "start_ns" 1 "commit_ns" 2
                   "ops" [{"kind" "w" "key" 0 "value" 200}]}]
                 ;; First pred-read sees k0=0, second sees k0=200
                 "predicate_reads" {"0/0" [[0 0]] "0/1" [[0 200]]}}
        bridge-result (bridge/classify-cp history)
        hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:rp :true nil] [:rp :true nil]] :time 0}
                    {:type :invoke :process 1 :f :txn :value [[:w :k0 200]] :time 1}
                    {:type :ok     :process 1 :f :txn :value [[:w :k0 200]] :time 2}
                    {:type :ok     :process 0 :f :txn
                     :value [[:rp :true {:k0 0}] [:rp :true {:k0 200}]] :time 3}])
        hand-result (cp-classify hand-hist)]
    {:probe "duplicate-pred-routing"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe 5: realtime-graph option presence.
;; Bridge always passes :additional-graphs [realtime-graph]. Strip it
;; for a hand-coded run and confirm that the *strict-ser* verdict
;; depends on it (i.e. realtime is the load-bearing piece).
;; =====================================================================
(defn probe-5-realtime-load-bearing []
  ;; Use the pred-read-missing-row case
  (let [hist (h/history
              [{:type :invoke :process -1 :f :init :value {:k0 0}}
               {:type :ok     :process -1 :f :init :value {:k0 0}}
               {:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
               {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
               {:type :invoke :process 1 :f :txn :value [[:rp [:= 100] nil]] :time 2}
               {:type :ok     :process 1 :f :txn :value [[:rp [:= 100] {}]] :time 3}])
        with-rt (cp-classify hist)
        without-rt (let [results (mapv (fn [m]
                                         {:model m
                                          :valid? (boolean
                                                   (:valid?
                                                    (cp/check {:consistency-models [m]} hist)))})
                                       consistency-lattice)
                         strongest (some (fn [r] (when (:valid? r) (:model r))) results)]
                     {:strongest strongest})]
    {:probe "realtime-load-bearing"
     :with-realtime    (some-> (:strongest with-rt) str)
     :without-realtime (some-> (:strongest without-rt) str)
     :realtime-matters? (not= (:strongest with-rt) (:strongest without-rt))}))

(defn -main [& args]
  (let [results [(probe-1-range-canonical)
                 (probe-2-in_set-singleton)
                 (probe-3-init-inference)
                 (probe-4-duplicate-pred-routing)
                 (probe-5-realtime-load-bearing)]
        out-file (or (first args)
                     "scripts/h10_bridge_audit/probes_results.json")]
    (spit out-file (json/write-str results))
    (println "wrote" out-file)
    (doseq [r results]
      (println (format "  %s: %s" (:probe r) (pr-str r))))))
