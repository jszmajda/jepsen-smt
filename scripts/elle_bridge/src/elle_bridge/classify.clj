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
            [elle.rw-register :as rw]
            [jepsen.history :as h])
  (:gen-class))

(defn key->elle [k]
  "Elle's rw-register checker prefers keyword keys."
  (keyword (str "k" k)))

(defn skel-tx->elle-pair
  "Convert one of our transactions into an [:invoke ... :ok/:fail ...]
   pair. The :invoke has nil for read-values (not yet observed); the
   :ok has the actual observed values."
  [{:strs [tid aborted ops]}]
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
                          filtered)]
    [{:type :invoke :process tid :f :txn :value invoke-mops}
     {:type (if aborted :fail :ok) :process tid :f :txn :value return-mops}]))

(defn history->elle
  "Convert our JSON history into an Elle history. We BEGIN every tx
   first, then COMMIT every tx — i.e. all :invoke ops precede all
   completion ops, mirroring the harness's BEGIN-all-then-COMMIT-all
   driver. This gives Elle a consistent realtime view."
  [history]
  (let [pairs (mapv skel-tx->elle-pair (get history "transactions"))
        invokes (mapv first pairs)
        completions (mapv second pairs)]
    (h/history (vec (concat invokes completions)))))

(defn classify-against
  "Check an Elle-formatted history against a single consistency model.
   Returns the full Elle result for that model."
  [elle-history model]
  (rw/check {:consistency-models [model]
             :sequential-keys? true
             :wfr-keys? true}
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
