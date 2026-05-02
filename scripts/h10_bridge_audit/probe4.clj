(ns probe4
  "H10 audit — Round 2 robustness probes (F3, F5) plus Round 3
   F4-trigger demo.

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
   - F3: bridge keeps the silent-default-to-[] semantics; the
     harness-side `observation_to_history_json` (R3) raises
     `PredicateReadShapeError` on missing `(tid, op_idx)` entries by
     default. The bridge layer is still a faithful translator of
     whatever JSON it gets — see f3a/f3b. R3 also adds a Python-side
     probe for the strict default + opt-out paths
     (`scripts/h10_bridge_audit/test_predicate_reads_validation.py`).
   - F5: bridge is a faithful translator; harness/skeleton layer is the
     right place to reject double-INSERT, not the bridge.

   Round 3 (R3) adds:
   - F4 trigger demo: `f4-short-same-kv-collision` shows cp's
     `:multiple-writes-of-same-value` exception fires on N=2 same-(k,v)
     histories. R2 framing 'long degenerate' was factually wrong; this
     probe pins the trigger empirically.

   Round 4 (R4) adds (RED_TEAM_H10_BRIDGE_R3.md F4 docstring tightening):
   - `f4-same-tx-no-trigger`: same-tx self-collision does NOT throw.
   - `f4-aborted-tx-no-trigger`: cross-tx where one tx is :fail/aborted
     does NOT throw (only committed writes count).
   The runner now also `System/exit 1`s if any probe records
   `:match? false`, closing the F4 enforcement gap noted in
   RED_TEAM_H10_BRIDGE_R3.md."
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
;; cp does NOT flag this as an anomaly (no WW-conflict surfaces);
;; both bridge and hand-coded baseline return :strict-serializable
;; with empty anomaly sets. (R2 red-team note: an earlier draft of
;; this docstring claimed this 'should' be a constraint violation;
;; that was hypothesized cp behavior, not actual. R3 corrected the
;; comment to match what the probe verifies.)
;; The probe still has value: it locks down the bridge's faithful
;; passthrough of cross-tx double-INSERT to cp, so a future
;; bridge-side rejection or translation tweak would diverge from the
;; hand-coded baseline.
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
     :description "two INSERT ops same key, different tx, no DELETE — cp silently accepts (no anomaly); bridge is faithful to that passthrough"
     :bridge-strongest (some-> (:strongest bridge-result) str)
     :hand-strongest   (some-> (:strongest hand-result) str)
     :bridge-anomalies (mapv str (:all-anomalies bridge-result))
     :hand-anomalies   (mapv str (:anomalies hand-result))
     :match? (= (:strongest bridge-result) (:strongest hand-result))}))

;; =====================================================================
;; Probe F4: short same-(k, v) collision empirically triggers cp's
;; `:multiple-writes-of-same-value` exception.
;;
;; R2 red-team finding: HYPOTHESES.md and classify.clj's narrative had
;; framed F4 as firing 'only on long degenerate histories the project
;; doesn't currently emit'. R2 demonstrated this was factually wrong
;; via a hand-coded N=2 history. R3 ports that proof into the audit so
;; the trigger condition is locked down: any (key, value) pair
;; committed by two write/insert ops fires the exception, regardless
;; of length. The project's current generators avoid the trigger by
;; convention (distinct values per tid), not by structure.
;;
;; This probe doesn't compare bridge vs hand — it's a pure
;; demonstration that the trigger fires on N=2. We try cp/check on a
;; minimal collision history and record whether the expected
;; ExceptionInfo class fires. `:fired? true` means the framing in the
;; classify.clj namespace docstring is empirically validated; if a
;; future cp upgrade silently changes the throw class, this probe
;; flags the drift.
;; =====================================================================
(defn probe-f4-short-same-kv-collision []
  (let [hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn :value [[:w :k0 1]] :time 0}
                    {:type :ok     :process 0 :f :txn :value [[:w :k0 1]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:w :k0 1]] :time 2}
                    {:type :ok     :process 1 :f :txn :value [[:w :k0 1]] :time 3}])
        outcome (try
                  (cp/check {:consistency-models [:strict-serializable]
                             :additional-graphs [elle-core/realtime-graph]}
                            hand-hist)
                  {:fired? false :ex-type nil :ex-class nil}
                  (catch clojure.lang.ExceptionInfo e
                    {:fired? true
                     :ex-type (str (:type (ex-data e)))
                     :ex-class (.getName (class e))})
                  (catch Throwable e
                    {:fired? true
                     :ex-type (str (class e))
                     :ex-class (.getName (class e))}))]
    {:probe "f4-short-same-kv-collision"
     :description "N=2 same-(key, value) write collision fires cp's :multiple-writes-of-same-value exception. R2 framing 'long degenerate' was wrong."
     :history-length 2
     :collision "(:k0, 1) committed by both T0 and T1"
     :fired? (:fired? outcome)
     :ex-type (:ex-type outcome)
     :ex-class (:ex-class outcome)
     :match? (and (:fired? outcome)
                  (= (:ex-type outcome)
                     ":elle.closed-predicate/multiple-writes-of-same-value"))}))

;; =====================================================================
;; Probe F4-narrow-1: same-tx same-(k,v) does NOT trigger.
;;
;; R4 (RED_TEAM_H10_BRIDGE_R3.md F4 docstring imprecision): the prose
;; in classify.clj's namespace docstring previously implied "any two
;; writes/inserts of same (k,v)" trigger the cp exception. The R3
;; review independently verified that same-tx self-collision does NOT
;; throw. This probe locks that empirical observation into the
;; automated audit so a future cp upgrade that started raising on
;; same-tx self-collision would surface as match=false.
;; =====================================================================
(defn probe-f4-same-tx-no-trigger []
  (let [hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn
                     :value [[:w :k0 1] [:w :k0 1]] :time 0}
                    {:type :ok     :process 0 :f :txn
                     :value [[:w :k0 1] [:w :k0 1]] :time 1}])
        outcome (try
                  (cp/check {:consistency-models [:strict-serializable]
                             :additional-graphs [elle-core/realtime-graph]}
                            hand-hist)
                  {:fired? false :ex-type nil :ex-class nil}
                  (catch clojure.lang.ExceptionInfo e
                    {:fired? true
                     :ex-type (str (:type (ex-data e)))
                     :ex-class (.getName (class e))})
                  (catch Throwable e
                    {:fired? true
                     :ex-type (str (class e))
                     :ex-class (.getName (class e))}))]
    {:probe "f4-same-tx-no-trigger"
     :description "same-tx [:w :k0 1] [:w :k0 1] does NOT fire :multiple-writes-of-same-value (locks down the negative case noted in RED_TEAM_H10_BRIDGE_R3.md F4 docstring imprecision)"
     :history-shape "T0: [[:w :k0 1] [:w :k0 1]] (single committed tx)"
     :fired? (:fired? outcome)
     :ex-type (:ex-type outcome)
     :ex-class (:ex-class outcome)
     :match? (false? (:fired? outcome))}))

;; =====================================================================
;; Probe F4-narrow-2: cross-tx with one aborted/failed does NOT trigger.
;;
;; R4 (same red-team finding): writes by an aborted/failed tx do NOT
;; count for cp's same-(k,v) collision. Two `[:w :k0 1]`s where one is
;; in a committed tx and the other in a failed tx must NOT throw. This
;; probe locks the second negative case into the audit.
;; =====================================================================
(defn probe-f4-aborted-tx-no-trigger []
  (let [hand-hist (h/history
                   [{:type :invoke :process -1 :f :init :value {:k0 0}}
                    {:type :ok     :process -1 :f :init :value {:k0 0}}
                    {:type :invoke :process 0 :f :txn :value [[:w :k0 1]] :time 0}
                    {:type :ok     :process 0 :f :txn :value [[:w :k0 1]] :time 1}
                    {:type :invoke :process 1 :f :txn :value [[:w :k0 1]] :time 2}
                    ;; T1 fails (rolled back); cp must not count it.
                    {:type :fail   :process 1 :f :txn :value [[:w :k0 1]] :time 3}])
        outcome (try
                  (cp/check {:consistency-models [:strict-serializable]
                             :additional-graphs [elle-core/realtime-graph]}
                            hand-hist)
                  {:fired? false :ex-type nil :ex-class nil}
                  (catch clojure.lang.ExceptionInfo e
                    {:fired? true
                     :ex-type (str (:type (ex-data e)))
                     :ex-class (.getName (class e))})
                  (catch Throwable e
                    {:fired? true
                     :ex-type (str (class e))
                     :ex-class (.getName (class e))}))]
    {:probe "f4-aborted-tx-no-trigger"
     :description "cross-tx same-(k,v) where one tx :fail does NOT fire :multiple-writes-of-same-value (only committed writes count)"
     :history-shape "T0 :ok [[:w :k0 1]]; T1 :fail [[:w :k0 1]]"
     :fired? (:fired? outcome)
     :ex-type (:ex-type outcome)
     :ex-class (:ex-class outcome)
     :match? (false? (:fired? outcome))}))

(defn -main [& args]
  (let [results [(probe-f3a-missing-pr-entry-consistent)
                 (probe-f3b-multi-missing)
                 (probe-f5a-double-insert-same-key)
                 (probe-f5b-double-insert-cross-tx)
                 (probe-f4-short-same-kv-collision)
                 (probe-f4-same-tx-no-trigger)
                 (probe-f4-aborted-tx-no-trigger)]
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
                           "n/a"))))
    ;; R4 fix (RED_TEAM_H10_BRIDGE_R3.md F4 enforcement gap): the runner
    ;; previously exited 0 even when one of the probes returned
    ;; match=false. A future cp upgrade silently changing a throw class
    ;; would land in JSON only and never block manual gating. Convert
    ;; the runner into a real CI gate by exiting non-zero whenever any
    ;; probe records match=false.
    (let [failures (filter #(false? (:match? %)) results)]
      (when (seq failures)
        (println (format "FAIL: %d probe(s) reported match=false: %s"
                         (count failures)
                         (vec (map :probe failures))))
        (System/exit 1)))))
