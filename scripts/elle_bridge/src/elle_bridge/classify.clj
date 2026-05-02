(ns elle-bridge.classify
  "Bridge to Elle's checkers. Two checker paths:
   - elle.rw-register for point-read histories (the default).
   - elle.closed-predicate for predicate-read histories whose predicates
     fall in closed-predicate's supported language (:true / [:= v]).
     Run alongside rw-register when the input has predicate reads AND
     every predicate is translatable.

   Note: elle.closed-predicate also accepts [:mod m t] natively, but the
   bridge's translate-predicate has no `mod` arm, so any 'mod' input is
   currently routed to :elle-bridge/untranslatable. If a future workload
   needs `mod` support, add the corresponding arm to translate-predicate
   below (see RED_TEAM_H10_BRIDGE.md F1, fixed 2026-04-27;
   regression-guarded by `scripts/h10_bridge_audit/lint_translate_predicate.py`
   per R3 — the lint cross-checks the 'Supported translations:' block
   against the cond arms and fires on either-side drift).

   Bridge-cp limitation (F4, R4 tightened restatement): cp throws
   `:elle.closed-predicate/multiple-writes-of-same-value` only when
   the SAME (key, value) pair is COMMITTED by two writes/inserts in
   DISTINCT transactions. Empirical scope (R3 hand-probes + R4
   probe-runner additions, see RED_TEAM_H10_BRIDGE_R3.md F4 docstring
   imprecision):
     - cross-tx, both committed:  TRIGGERS  (probe-f4-short-same-kv-collision)
     - same-tx, both ops in T0:   does NOT trigger
                                  (probe-f4-same-tx-no-trigger)
     - cross-tx with one tx
       aborted/failed:            does NOT trigger
                                  (probe-f4-aborted-tx-no-trigger)
   The trigger is the cross-tx same-(k,v) collision among COMMITTED
   transactions in cp's processing, NOT history length and NOT
   intra-tx self-collision. N=2 with `T0:[:w :k0 1]; T1:[:w :k0 1]`
   (both committed) is sufficient. The R2 framing 'long degenerate
   histories' was factually wrong; an earlier R3 framing 'any two
   writes/inserts of same (k,v)' was also too broad. The project's
   current generators (campaign.py, e13_boundary_map.py) avoid the
   trigger by emitting distinct values (`100 + tid * 100`), but this
   is a convention, not a structural property.

   Input JSON schema (per transaction):
     {tid, aborted, start_ns, commit_ns,
      ops: [{kind: 'r'|'w'|'pr', key?, value?, observed?,
             predicate?: ['all'] | ['eq', 'v', N]
                       | ['range', 'v', N, N]    (zero-width)
                       | ['in_set', 'v', [N]]    (singleton)
                       | ...                     (otherwise untranslatable)}]}

   Output: a map with both classifiers' verdicts when applicable."
  (:require [clojure.data.json :as json]
            [clojure.java.io :as io]
            [elle.core :as elle-core]
            [elle.rw-register :as rw]
            [elle.closed-predicate :as cp]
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
  ;; rw-register doesn't support predicate reads; drop them from this
  ;; conversion. closed-predicate gets its own translation path.
  (let [filtered (filter #(#{"r" "w"} (get % "kind")) ops)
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

;; ============================================================
;; closed-predicate path
;;
;; Translate our predicate JSON to closed-predicate's language. Returns
;; the closed-predicate predicate, or :elle-bridge/untranslatable if
;; our predicate doesn't fit closed-predicate's supported subset.
;; ============================================================

(defn translate-predicate
  "Map our predicate format to closed-predicate's language.
   Supported translations:
     ['all']                                    -> :true
     ['eq', 'v', N]                             -> [:= N]
     ['range', 'v', N, N]   (zero-width range)  -> [:= N]
     ['in_set', 'v', [N]]   (singleton set)     -> [:= N]
     ['eq', 'k', N]                             -> :elle-bridge/untranslatable
                                                   (closed-predicate predicates
                                                    apply to value, not key)
   Per RED_TEAM_E13_ROUND5 finding 2, the canonicalization expands
   cp-supported coverage to include zero-width range and singleton in_set
   forms which are semantically equivalent to [:= N]."
  [pred-json]
  (cond
    (nil? pred-json)
    :elle-bridge/untranslatable
    (= (first pred-json) "all")
    :true
    (and (= (first pred-json) "eq")
         (= (nth pred-json 1) "v")
         (integer? (nth pred-json 2)))
    [:= (nth pred-json 2)]
    ;; Zero-width range -> equality
    (and (= (first pred-json) "range")
         (= (nth pred-json 1) "v")
         (= (count pred-json) 4)
         (integer? (nth pred-json 2))
         (integer? (nth pred-json 3))
         (= (nth pred-json 2) (nth pred-json 3)))
    [:= (nth pred-json 2)]
    ;; Singleton in_set -> equality
    (and (= (first pred-json) "in_set")
         (= (nth pred-json 1) "v")
         (sequential? (nth pred-json 2))
         (= 1 (count (nth pred-json 2)))
         (integer? (first (nth pred-json 2))))
    [:= (first (nth pred-json 2))]
    :else
    :elle-bridge/untranslatable))

(defn cp-mops-for-tx
  "Convert one of our transactions to closed-predicate mops. Iterate
   with the original op index so multiple identical predicate reads
   each get a distinct lookup key into predicate-reads.

   Documented behaviors (per RED_TEAM_H10_BRIDGE.md, R1 2026-04-27):
   - F3: if a `pr` op's `tid/op_idx` key is missing from
     `predicate-reads`, the result-set defaults to `[]` (empty match).
     This is intentional but masks Python-side typos in the harness.
     The bridge is the wrong place to reject — `[]` is a legitimate
     observation. Probe `f3-missing-pr-entry` exercises this.
   - F5: a tx with two INSERT ops on the same key is passed through
     to closed-predicate without rejection. cp itself silently accepts
     this (no anomaly emitted). The harness/skeleton layer is the
     correct place to validate input shape; the bridge is a faithful
     translator. Probe `f5-double-insert-same-key` documents this."
  [{:strs [tid ops] :as tx} predicate-reads]
  (let [translated
        (->> ops
             (map-indexed (fn [j op] [j op]))
             (remove (fn [[_ op]] (= (get op "kind") "abort")))
             (map (fn [[j op]]
                    (case (get op "kind")
                      "r"  {:invoke [:r (key->elle (get op "key")) nil]
                            :ok    [:r (key->elle (get op "key"))
                                    (get op "observed")]}
                      "w"  {:invoke [:w (key->elle (get op "key"))
                                     (get op "value")]
                            :ok    [:w (key->elle (get op "key"))
                                    (get op "value")]}
                      "insert" {:invoke [:insert (key->elle (get op "key"))
                                         (get op "value")]
                                :ok    [:insert (key->elle (get op "key"))
                                        (get op "value")]}
                      "delete" {:invoke [:delete (key->elle (get op "key"))]
                                :ok    [:delete (key->elle (get op "key"))]}
                      "pr" (let [tp (translate-predicate (get op "predicate"))]
                             (if (= tp :elle-bridge/untranslatable)
                               :elle-bridge/untranslatable
                               (let [pr-key (str tid "/" j)
                                     rows (get predicate-reads pr-key [])
                                     vset (into {} (map (fn [[k v]]
                                                          [(key->elle k) v])
                                                        rows))]
                                 {:invoke [:rp tp nil]
                                  :ok    [:rp tp vset]})))))))]
    (if (some #{:elle-bridge/untranslatable} translated)
      :elle-bridge/untranslatable
      [(mapv :invoke translated)
       (mapv :ok translated)])))

(defn build-cp-history
  "Build a closed-predicate history from our JSON history, or return
   :elle-bridge/untranslatable if any tx contains an unsupported
   predicate. Init op enumerates initially-populated keys at value 0;
   keys that any tx INSERTs are emitted as 'unborn' (omitted from the
   init map), so closed-predicate models the lifecycle correctly. Per
   RED_TEAM_INSERT_DELETE recommendation 5."
  [history]
  (let [txs (get history "transactions")
        ;; Determine n_keys from the maximum key referenced by ANY op
        ;; (including insert/delete, not just point reads/writes).
        max-key (apply max -1
                       (concat [-1]
                               (for [tx txs
                                     op (get tx "ops")
                                     :when (#{"r" "w" "insert" "delete"}
                                             (get op "kind"))]
                                 (get op "key"))))
        n-keys (max 1 (inc max-key))
        ;; A key is "unborn" iff some tx INSERTs it. Initially-populated
        ;; keys appear in init at value 0; unborn keys are omitted, so
        ;; closed-predicate sees them as not-yet-existing until inserted.
        inserted-keys (set (for [tx txs
                                 op (get tx "ops")
                                 :when (= "insert" (get op "kind"))]
                             (get op "key")))
        init-value (into {} (for [k (range n-keys)
                                  :when (not (contains? inserted-keys k))]
                              [(key->elle k) 0]))
        ;; Build a flat (tid->op_idx string) -> rows lookup for predicate reads
        ;; from the observation. Our JSON has 'observed' on read ops;
        ;; predicate reads need a per-(tid,op_idx) result set, which is
        ;; passed as the top-level 'predicate_reads' map.
        pr-map (or (get history "predicate_reads") {})
        pairs (map (fn [tx]
                     (let [pair (cp-mops-for-tx tx pr-map)]
                       (when (not= pair :elle-bridge/untranslatable)
                         (let [[invoke-mops return-mops] pair
                               tid (get tx "tid")
                               aborted (get tx "aborted")
                               start-t (get tx "start_ns")
                               commit-t (get tx "commit_ns")
                               invoke-op (cond-> {:type :invoke :process tid
                                                  :f :txn :value invoke-mops}
                                           start-t (assoc :time start-t))
                               return-op (cond-> {:type (if aborted :fail :ok)
                                                  :process tid :f :txn
                                                  :value return-mops}
                                           commit-t (assoc :time commit-t))]
                           [invoke-op return-op]))))
                   txs)]
    (if (some nil? pairs)
      :elle-bridge/untranslatable
      (let [client-ops (vec (apply concat pairs))
            ordered (if (every? :time client-ops)
                      (vec (sort-by :time client-ops))
                      client-ops)
            init-ops [{:type :invoke :process -1 :f :init :value init-value}
                      {:type :ok     :process -1 :f :init :value init-value}]]
        (h/history (vec (concat init-ops ordered)))))))

(defn classify-cp
  "Run elle.closed-predicate's check on a translated history.
   Returns a map analogous to (classify) but using closed-predicate's
   per-model semantics, or {:supported false} if input is untranslatable."
  [history]
  (let [cp-hist (build-cp-history history)]
    (if (= cp-hist :elle-bridge/untranslatable)
      {:supported false
       :reason "history contains a predicate not in closed-predicate's language"}
      (let [results (mapv (fn [m]
                            {:model m
                             :valid? (boolean
                                      (:valid?
                                       (cp/check
                                        {:consistency-models [m]
                                         :additional-graphs [elle-core/realtime-graph]}
                                        cp-hist)))})
                          consistency-lattice)
            strongest (some (fn [r] (when (:valid? r) (:model r))) results)
            all-result (cp/check {:consistency-models consistency-lattice
                                  :additional-graphs [elle-core/realtime-graph]}
                                 cp-hist)]
        {:supported true
         :strongest strongest
         :results results
         :all-anomalies (vec (keys (:anomalies all-result)))}))))

(defn pretty-cp-result [result]
  (if (:supported result)
    {:supported true
     :strongest-consistency (some-> (:strongest result) str)
     :per-model (mapv (fn [r]
                        {:model (str (:model r))
                         :valid (boolean (:valid? r))})
                      (:results result))
     :anomaly-types (mapv str (:all-anomalies result))}
    {:supported false :reason (:reason result)}))

(defn classify-both
  "Classify with both rw-register and closed-predicate (when applicable).
   Returns a map with both verdicts so the comparison is side-by-side."
  [history]
  (let [rw-result (pretty-result (classify (history->elle history)))
        cp-result (pretty-cp-result (classify-cp history))]
    (assoc rw-result :closed-predicate cp-result)))

(defn -main [& args]
  (let [reader (if (seq args)
                 (io/reader (first args))
                 *in*)
        input (json/read reader)
        results (if (contains? input "histories")
                  (mapv classify-both (get input "histories"))
                  (classify-both input))]
    (println (json/write-str results))))
