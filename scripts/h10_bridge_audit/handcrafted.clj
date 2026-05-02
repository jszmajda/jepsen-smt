(ns handcrafted
  "H10 bridge faithfulness audit — hand-driven Elle baselines.

   For each curated boundary case, construct an Elle history *by hand*
   (no use of the project's bridge translation) and run elle.rw-register
   and elle.closed-predicate directly. Report the verdict for each case
   so it can be compared side-by-side with the bridge's output.

   Cases here mirror those selected in run_bridge.py. Each case is hand-
   coded in Clojure with a fresh eye toward what an Elle user would
   actually write, looking at how elle.closed-predicate's docstring
   describes the API.

   Run with `lein run -m handcrafted` from the bridge dir, OR via the
   audit driver script."
  (:require [clojure.pprint :refer [pprint]]
            [clojure.data.json :as json]
            [elle.core :as elle-core]
            [elle.rw-register :as rw]
            [elle.closed-predicate :as cp]
            [jepsen.history :as h])
  (:gen-class))

(defn k->kw [k] (keyword (str "k" k)))

(def consistency-lattice
  [:strict-serializable :serializable :snapshot-isolation :read-committed])

(defn classify-strongest
  "Run a checker fn (cp/check or rw/check) over all consistency models
   and return the strongest valid one (using checker-supplied opts)."
  [check-fn opts hist]
  (let [results (mapv (fn [m]
                        {:model m
                         :valid? (boolean
                                  (:valid?
                                   (check-fn (assoc opts :consistency-models [m])
                                             hist)))})
                      consistency-lattice)
        strongest (some (fn [r] (when (:valid? r) (:model r))) results)
        all (check-fn (assoc opts :consistency-models consistency-lattice) hist)]
    {:strongest strongest
     :per-model results
     :anomalies (vec (keys (:anomalies all)))}))

;; ============================================================
;; rw-register baseline (point reads/writes only)
;; ============================================================

(defn rw-classify [hist]
  (classify-strongest
   rw/check
   {:sequential-keys? true
    :wfr-keys? true
    :additional-graphs [elle-core/realtime-graph]}
   hist))

;; ============================================================
;; closed-predicate baseline
;; ============================================================

(defn cp-classify [hist]
  (classify-strongest
   cp/check
   {:additional-graphs [elle-core/realtime-graph]}
   hist))

;; ============================================================
;; Hand-coded cases. Each is a fn returning either:
;;   {:rw [...]}  -- rw-register-suitable history
;;   {:cp [...]}  -- closed-predicate history
;;   {:rw [...] :cp [...]} -- both
;;   {:cp :untranslatable} -- predicate not in cp's language
;; ============================================================

(defn case-1-membership-phantom-eq
  "T0 reads pred=eq,v,0 twice (sees both keys initial, then only key 1
   after T1's write); T1 writes (0,100). Ts: T0=[0,1], T1=[2,3]."
  []
  ;; rw-register has no predicate support; encode predicate-reads as
  ;; nothing (just T1 writes). Since T0 has no point reads/writes, the
  ;; rw projection is an empty txn for T0 — probably trivially valid.
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]
   :cp [;; Init: keys 0,1 both at 0
        {:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
        ;; T0
        {:type :invoke :process 0 :f :txn
         :value [[:rp [:= 0] nil] [:rp [:= 0] nil]] :time 0}
        {:type :ok     :process 0 :f :txn
         :value [[:rp [:= 0] {:k0 0 :k1 0}] [:rp [:= 0] {:k1 0}]] :time 1}
        ;; T1
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]})

(defn case-2-value-phantom-all
  "T0 reads pred=all twice; sees {k0:0,k1:0} then {k0:100,k1:0}. T1
   writes (0,100). Tx times sequential."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :invoke :process 0 :f :txn
         :value [[:rp :true nil] [:rp :true nil]] :time 0}
        {:type :ok     :process 0 :f :txn
         :value [[:rp :true {:k0 0 :k1 0}] [:rp :true {:k0 100 :k1 0}]]
         :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]})

(defn case-3-phantom-neq
  "T0 pred=neq,v,0 twice; T1 writes (0,100). cp: neq is untranslatable."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]
   :cp :untranslatable})

(defn case-4-RYOW-predicate
  "T0 writes (0,100), then pred-reads neq,v,0 (own write should match).
   cp untranslatable (neq)."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}]
   :cp :untranslatable})

(defn case-5-aborted-predicate-reader
  "T0 pred=all then aborts; T1 writes (0,100). T0's reads should be
   ignored. cp: T0 must be :fail."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        ;; aborted -> :fail
        {:type :fail :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :invoke :process 0 :f :txn :value [[:rp :true nil]] :time 0}
        {:type :fail   :process 0 :f :txn
         :value [[:rp :true {:k0 0 :k1 0}]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:w :k0 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:w :k0 100]] :time 3}]})

(defn case-6-insert-phantom
  "T0 pred=eq,v,100 twice; T1 inserts (1, 100). T0 sees [] then [(1,100)].
   rw-register doesn't accept :insert/:delete mops — bridge strips them.
   Mirror that here so rw-register has a valid history (just empty txns)."
  []
  ;; Keys: only key 1 is referenced by INSERT; key 0 is mentioned in n_keys
  ;; but never inserted. Bridge treats key 0 as initially populated at 0
  ;; (since no INSERT touches it). Use that here.
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}]
   :cp [;; init has only k0; k1 is unborn until inserted
        {:type :invoke :process -1 :f :init :value {:k0 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0}}
        {:type :invoke :process 0 :f :txn
         :value [[:rp [:= 100] nil] [:rp [:= 100] nil]] :time 0}
        {:type :ok     :process 0 :f :txn
         :value [[:rp [:= 100] {}] [:rp [:= 100] {:k1 100}]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:insert :k1 100]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:insert :k1 100]] :time 3}]})

(defn case-7-delete-phantom
  "T0 pred=all twice; T1 deletes key 0. T0 sees both then only k1.
   rw-register: bridge strips delete; both txns are empty for rw."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :invoke :process 0 :f :txn
         :value [[:rp :true nil] [:rp :true nil]] :time 0}
        {:type :ok     :process 0 :f :txn
         :value [[:rp :true {:k0 0 :k1 0}] [:rp :true {:k1 0}]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:delete :k0]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:delete :k0]] :time 3}]})

(defn case-8-concurrent-insert-both-saw-empty
  "T0 pred=all = []; insert (0,100). T1 pred=all = []; insert (0,200).
   start_ns: T0=0, T1=1. commit_ns: T0=3, T1=2 — overlap, T1 commits first.
   rw: predicate read + insert both stripped, both txns empty."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :invoke :process 1 :f :txn :value [] :time 1}
        {:type :ok     :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 0 :f :txn :value [] :time 3}]
   :cp [;; init: empty universe (no keys)
        {:type :invoke :process -1 :f :init :value {}}
        {:type :ok     :process -1 :f :init :value {}}
        {:type :invoke :process 0 :f :txn
         :value [[:rp :true nil] [:insert :k0 100]] :time 0}
        {:type :invoke :process 1 :f :txn
         :value [[:rp :true nil] [:insert :k0 200]] :time 1}
        {:type :ok     :process 1 :f :txn
         :value [[:rp :true {}] [:insert :k0 200]] :time 2}
        {:type :ok     :process 0 :f :txn
         :value [[:rp :true {}] [:insert :k0 100]] :time 3}]})

(defn case-9-delete-removes-from-pred-result
  "T0 w(0,100); T1 pred=eq,v,100 = [(0,100)]; T2 delete(0); T3 pred=eq,v,100 = [].
   rw: T1, T3 (predicate-only) and T2 (delete-only) projected to empty."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}
        {:type :invoke :process 2 :f :txn :value [] :time 4}
        {:type :ok     :process 2 :f :txn :value [] :time 5}
        {:type :invoke :process 3 :f :txn :value [] :time 6}
        {:type :ok     :process 3 :f :txn :value [] :time 7}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0}}
        {:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:rp [:= 100] nil]] :time 2}
        {:type :ok     :process 1 :f :txn
         :value [[:rp [:= 100] {:k0 100}]] :time 3}
        {:type :invoke :process 2 :f :txn :value [[:delete :k0]] :time 4}
        {:type :ok     :process 2 :f :txn :value [[:delete :k0]] :time 5}
        {:type :invoke :process 3 :f :txn :value [[:rp [:= 100] nil]] :time 6}
        {:type :ok     :process 3 :f :txn :value [[:rp [:= 100] {}]] :time 7}]})

(defn case-10-S2-shape-delete-pred-all-sequential
  "T0 pred=all = full; T1 delete(0); T2 pred=all = post-delete.
   rw: all three txns empty (predicate-only / delete-only)."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}
        {:type :invoke :process 2 :f :txn :value [] :time 4}
        {:type :ok     :process 2 :f :txn :value [] :time 5}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0 :k1 0}}
        {:type :invoke :process 0 :f :txn :value [[:rp :true nil]] :time 0}
        {:type :ok     :process 0 :f :txn
         :value [[:rp :true {:k0 0 :k1 0}]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:delete :k0]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:delete :k0]] :time 3}
        {:type :invoke :process 2 :f :txn :value [[:rp :true nil]] :time 4}
        {:type :ok     :process 2 :f :txn :value [[:rp :true {:k1 0}]] :time 5}]})

(defn case-11-INSERT-DELETE-INSERT-NULL
  "T0 insert(0,1); T1 delete(0); T2 insert(0,5); T3 read(0)=NULL.
   real-time T0<T1<T2<T3.
   rw: T0/T1/T2 stripped (insert/delete); T3 reads :k0 nil."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [] :time 0}
        {:type :ok     :process 0 :f :txn :value [] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}
        {:type :invoke :process 2 :f :txn :value [] :time 4}
        {:type :ok     :process 2 :f :txn :value [] :time 5}
        {:type :invoke :process 3 :f :txn :value [[:r :k0 nil]] :time 6}
        {:type :ok     :process 3 :f :txn :value [[:r :k0 nil]] :time 7}]
   :cp [;; key 0 is inserted by T0, so it's unborn at init
        {:type :invoke :process -1 :f :init :value {}}
        {:type :ok     :process -1 :f :init :value {}}
        {:type :invoke :process 0 :f :txn :value [[:insert :k0 1]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:insert :k0 1]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:delete :k0]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:delete :k0]] :time 3}
        {:type :invoke :process 2 :f :txn :value [[:insert :k0 5]] :time 4}
        {:type :ok     :process 2 :f :txn :value [[:insert :k0 5]] :time 5}
        {:type :invoke :process 3 :f :txn :value [[:r :k0 nil]] :time 6}
        {:type :ok     :process 3 :f :txn :value [[:r :k0 nil]] :time 7}]})

(defn case-12-pred-read-missing-row-rt
  "T0 w(0,100); T1 pred=eq,v,100 returns [].  Real-time T0<T1."
  []
  {:rw [{:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
        {:type :invoke :process 1 :f :txn :value [] :time 2}
        {:type :ok     :process 1 :f :txn :value [] :time 3}]
   :cp [{:type :invoke :process -1 :f :init :value {:k0 0}}
        {:type :ok     :process -1 :f :init :value {:k0 0}}
        {:type :invoke :process 0 :f :txn :value [[:w :k0 100]] :time 0}
        {:type :ok     :process 0 :f :txn :value [[:w :k0 100]] :time 1}
        {:type :invoke :process 1 :f :txn :value [[:rp [:= 100] nil]] :time 2}
        {:type :ok     :process 1 :f :txn :value [[:rp [:= 100] {}]] :time 3}]})

(def CASES
  [["membership-phantom (eq)"                            case-1-membership-phantom-eq]
   ["value-phantom (all)"                                case-2-value-phantom-all]
   ["phantom (neq)"                                      case-3-phantom-neq]
   ["RYOW predicate"                                     case-4-RYOW-predicate]
   ["aborted predicate reader"                           case-5-aborted-predicate-reader]
   ["insert-phantom"                                     case-6-insert-phantom]
   ["delete-phantom"                                     case-7-delete-phantom]
   ["concurrent-INSERT both saw empty"                   case-8-concurrent-insert-both-saw-empty]
   ["delete-removes-from-pred-result"                    case-9-delete-removes-from-pred-result]
   ["S2-shape DELETE pred=all sequential"                case-10-S2-shape-delete-pred-all-sequential]
   ["INSERT-DELETE-INSERT-NULL (real-time forces last)"  case-11-INSERT-DELETE-INSERT-NULL]
   ["pred-read missing-row (real-time T0<T1)"            case-12-pred-read-missing-row-rt]])

(defn run-case [[nm builder]]
  (let [{:keys [rw cp]} (builder)
        rw-result (when rw
                    (rw-classify (h/history rw)))
        cp-result (cond
                    (= cp :untranslatable) {:untranslatable true}
                    cp (cp-classify (h/history cp)))]
    {:name nm
     :rw rw-result
     :cp cp-result}))

(defn -main [& args]
  (let [results (mapv run-case CASES)
        out (mapv (fn [{:keys [name rw cp]}]
                    {:name name
                     :rw {:strongest (some-> (:strongest rw) str)
                          :anomalies (mapv str (:anomalies rw))}
                     :cp (cond
                           (:untranslatable cp) {:untranslatable true}
                           cp {:strongest (some-> (:strongest cp) str)
                               :anomalies (mapv str (:anomalies cp))})})
                  results)
        json-str (json/write-str out)
        out-file (or (first args)
                     "scripts/h10_bridge_audit/handcrafted_verdicts.json")]
    (spit out-file json-str)
    (println "wrote" out-file)
    ;; Also print compact summary to stdout
    (doseq [r out]
      (let [rw (-> r :rw :strongest (or "(none)"))
            cp-r (:cp r)
            cp (cond (:untranslatable cp-r) "untranslatable"
                     :else (-> cp-r :strongest (or "(none)")))]
        (println (format "  %-50s rw=%-22s cp=%s" (:name r) rw cp))))))
