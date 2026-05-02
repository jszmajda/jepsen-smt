(defproject h10-bridge-audit "0.1.0"
  :description "Hand-driven Elle baselines for bridge faithfulness audit"
  :dependencies [[org.clojure/clojure "1.12.4"]
                 [elle "0.2.7-SNAPSHOT"]
                 [org.clojure/data.json "2.5.0"]
                 [spootnik/unilog "0.7.32"]]
  :source-paths ["." "../elle_bridge/src"]
  :main handcrafted)
