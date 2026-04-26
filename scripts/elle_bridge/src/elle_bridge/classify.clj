(ns elle-bridge.classify
  "Thin shim: read a JSON-encoded history from stdin or a file argument,
   convert to Elle's expected operation-sequence format, run Elle's
   rw-register checker, emit the verdict as JSON on stdout.

   Input JSON schema:
     {\"transactions\": [
        {\"tid\": 0, \"aborted\": false,
         \"ops\": [{\"kind\": \"r\", \"key\": 0, \"value\": null, \"observed\": 0},
                  {\"kind\": \"w\", \"key\": 1, \"value\": 100, \"observed\": null},
                  ...]}
        ...]}

   Output JSON schema:
     {\"valid\": \"true\" | \"false\" | \"unknown\",
      \"anomaly-types\": [\"...\"],
      \"summary\": \"...\",
      \"raw\": ...}"
  (:require [clojure.data.json :as json]
            [clojure.java.io :as io]
            [elle.core :as elle-core]
            [elle.rw-register :as rw]
            [jepsen.history :as h])
  (:gen-class))

(defn key->elle [k]
  "Elle's rw-register checker prefers keyword keys."
  (keyword (str "k" k)))

(defn skel-tx->elle-pair
  "Convert one of our transactions into an [:invoke ... :ok/:fail ...]
   pair, populating :time from the harness's start_ns/commit_ns when
   available. Time fields let Elle construct realtime ordering edges
   between transactions whose intervals don't overlap."
  [{:strs [tid aborted ops start_ns commit_ns]}]
  (let [filtered (filter #(not= (get % "kind") "abort") ops)
        invoke-mops (mapv (fn [op]
                            (case (get op "kind")
                              "r" [:r (key->elle (get op "key")) nil]
                              "w" [:w (key->elle (get op "key"))
                                   (get op "value")]))
                          filtered)
        return-mops (mapv (fn [op]
                            (case (get op "kind")
                              "r" [:r (key->elle (get op "key"))
                                   (get op "observed")]
                              "w" [:w (key->elle (get op "key"))
                                   (get op "value")]))
                          filtered)
        invoke-op (cond-> {:type :invoke :process tid :f :txn :value invoke-mops}
                    start_ns (assoc :time start_ns))
        return-op (cond-> {:type (if aborted :fail :ok)
                           :process tid :f :txn :value return-mops}
                    commit_ns (assoc :time commit_ns))]
    [invoke-op return-op]))

(defn history->elle
  "Convert our JSON history into an Elle history. Order ops by their
   :time field when available so Elle's realtime-graph machinery sees
   the actual concurrency pattern. Falls back to BEGIN-all-then-
   COMMIT-all when times are absent."
  [history]
  (let [pairs (mapv skel-tx->elle-pair (get history "transactions"))
        ops (vec (apply concat pairs))
        ;; Sort by :time if present on every op; otherwise interleave
        ;; invoke-then-return-by-tid (BEGIN-all then COMMIT-all).
        ordered (if (every? :time ops)
                  (vec (sort-by :time ops))
                  (let [invokes (mapv first pairs)
                        completions (mapv second pairs)]
                    (vec (concat invokes completions))))]
    (h/history ordered)))

(defn classify-against
  "Check an Elle-formatted history against a single consistency model.
   Returns the full Elle result for that model.
   :additional-graphs adds realtime ordering edges based on :time fields
   (per RED_TEAM_E13_CORPUS finding — without realtime evidence Elle
   can't construct anti-dep edges between concurrent-looking txs)."
  [elle-history model]
  (rw/check {:consistency-models [model]
             :sequential-keys? true
             :wfr-keys? true
             :additional-graphs [elle-core/realtime-graph]}
            elle-history))

(def consistency-lattice
  "From strongest to weakest. We report the strongest model the history
   is consistent with."
  [:strict-serializable
   :serializable
   :snapshot-isolation
   :read-committed])

(defn classify
  "Test the history against each model in the lattice from strongest to
   weakest. Return a map of {:strongest, :results, :all-anomalies}."
  [elle-history]
  (let [results (mapv (fn [m]
                        {:model m
                         :valid? (boolean (:valid? (classify-against elle-history m)))})
                      consistency-lattice)
        strongest (some (fn [r] (when (:valid? r) (:model r))) results)
        all-result (rw/check {:consistency-models consistency-lattice
                              :sequential-keys? true
                              :wfr-keys? true}
                             elle-history)]
    {:strongest strongest
     :results results
     :all-anomalies (vec (keys (:anomalies all-result)))}))

(defn pretty-result [result]
  {:strongest-consistency (some-> (:strongest result) str)
   :per-model (mapv (fn [r]
                      {:model (str (:model r))
                       :valid (boolean (:valid? r))})
                    (:results result))
   :anomaly-types (mapv str (:all-anomalies result))})

(defn -main [& args]
  (let [reader (if (seq args)
                 (io/reader (first args))
                 *in*)
        input (json/read reader)
        ;; If input has "histories", batch-mode; else single-mode.
        results (if (contains? input "histories")
                  (mapv (fn [h] (pretty-result (classify (history->elle h))))
                        (get input "histories"))
                  (pretty-result (classify (history->elle input))))]
    (println (json/write-str results))))
