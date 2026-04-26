(defproject elle-bridge "0.1.0"
  :description "Thin shim that calls Elle's checker on a JSON-encoded history"
  :dependencies [[org.clojure/clojure "1.12.4"]
                 [elle "0.2.7-SNAPSHOT"]
                 [org.clojure/data.json "2.5.0"]
                 ; unilog is required by io.jepsen/history but only
                 ; pulled in transitively under Elle's :dev profile,
                 ; so we declare it directly.
                 [spootnik/unilog "0.7.32"]]
  :main elle-bridge.classify
  :aot [elle-bridge.classify]
  :uberjar-name "elle-bridge.jar")
