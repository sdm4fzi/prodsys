# prodsys v2 – Anforderungen

Stand 05.12.2026, nach deinem Review überarbeitet. Ausgangspunkt für v2, noch kein Umsetzungsplan.
Was sich durch das Review geändert hat, steht in Abschnitt 7. Der Stand nach der zweiten Runde (Paket, Tests, Übersetzer, Kundenmodelle, Challenge, Frontend und Backend) steht in Abschnitt 8. Die Bewertung als Grundlage für autonome PPS und die Anforderungen daraus stehen in Abschnitt 3 unter N. Der Stand nach der dritten Runde (alle v1-Szenarien, Erweiterungen mit Manifest, Bausteine für Agenten, Nähte nach außen, Verkehr, Zustand) steht in Abschnitt 9.

Die Kundenfälle sind hier neutral benannt (Spritzguss, Sensormontage, Sondercontainerbau), weil das Repo öffentlich ist.

**Status je Anforderung**

| Zeichen | Bedeutung |
|---|---|
| ✔ | im Spike gezeigt (`prototypes/v2_core`, lauffähig) |
| ◐ | teilweise gezeigt oder nur vereinfacht |
| ○ | offen, nur als Anforderung erfasst |

---

## 1. Leitbild

1. **Der Kern kennt fünf Tabellen und eine Regel.** Er kennt keine Maschinen, Werker, Lose, Pläne oder Fertigungsprinzipien.
2. **Alles, was heute ein eigener Mechanismus ist, wird eine Zeile in einer Tabelle.** Rüsten, Transport, Werker, Werkzeug, Puffer, WIP-Grenze, Zelle, Wartung, Plan.
3. **Das Datenmodell darf beliebig reich sein, es wird in die Tabellen übersetzt.** Implizite Zuordnung (Fähigkeiten) und explizite Zuordnung (diese Maschine, dieser Artikel, dieser Schritt) landen in derselben Tabelle.
4. **Das Modell wächst mit der Planungsstufe.** Was noch nicht modelliert ist, ist eine benannte Annahme, kein Platzhalter-Objekt.
5. **Log, Plan und Ist-Daten haben dasselbe Format.** Daraus folgen Auswertung, Plan nachfahren und Modell-Inferenz ohne Sonderwege.

### Die fünf Tabellen

| Tabelle | Inhalt | Beispiele |
|---|---|---|
| **Pool** | alles Zählbare, das Arbeit eine Zeit lang belegt | Maschine, Werker, FTS, Kran, Werkzeug, Pufferplätze, WIP-Grenze, Zelle |
| **Token** | alles, was fließt; enthält Tokens, steht für eine Menge | Teil, Tray, Los, Bausatz, Container, Wartungsauftrag |
| **Option** | eine Zeile der Eignungstabelle: Schritt → Belegungen, Dauer, Rüstzustand, Ort, Verbrauch/Erzeugnis | „M22 fertigt A100 mit WZ1, 31 s, 4 Kavitäten" |
| **Route** | die Schritte, die ein Token noch braucht | Liste; Optionen dürfen sie erweitern |
| **Place** | Ort mit Koordinaten, optional Verbindungen | Station, Bucht, Fördererabschnitt |

### Die Regel

> Ein Bedarf (Token × Option) startet, wenn das Token am Ort ist und jede Belegungsgruppe einen freien, verfügbaren Pool hat.

Abgeleitet, ohne eigene Mechanik:

| Situation | Folge |
|---|---|
| Token nicht am Ort | Transportbedarf (gleiche Regel, Pools sind Transportmittel) |
| belegter beweglicher Pool steht woanders | er fährt zuerst zum Ort |
| Pool im falschen Rüstzustand | erst Rüsten (eigene Belegungen, z. B. Einrichter) |
| Zielort hat Pufferplätze | ein Platz ist eine weitere Belegung des Transports |
| Station hat Ausgangspuffer | Station bleibt belegt, bis ein Platz frei ist (Blockieren) |

Drei Zusätze, die die Challenge erzwungen hat:

| Zusatz | Wofür |
|---|---|
| **Verfügbarkeit** – ein Pool kann ausfallen; laufende Arbeit pausiert und läuft weiter | Schichten, Störungen, Linienstopp |
| **Gehaltene Belegungen** – ein Token behält einen Pool über mehrere Schritte | Auftragsfreigabe/CONWIP, Bucht, Zelle |
| **Routen-Änderung** – eine Option fügt Schritte ein | Nacharbeitsschleife, Unter-Route einer Zelle |

---

## 2. Befund heute

| Bereich | Befund | Beleg |
|---|---|---|
| Matching | 10 Prozesstypen prüfen sich paarweise per `isinstance`; Kompatibilität wird über Dummy-Produkte und Dummy-Requests vorberechnet | `simulation/process.py`, `process_matcher.py` (878 Zeilen) |
| Abläufe | 9 Request-Typen, 8 Handler mit fast gleichem Holen/Ablegen/Nacharbeit; `Request` hat rund 25 optionale Felder | `request.py`, `process_handlers/*` |
| Steuerung | `Controller` 1598 Zeilen, davon rund 158 nur für Plan-Nachfahren und eingeschobenes Rüsten; 81 `getattr`/`hasattr` | `simulation/control.py` |
| Abhängigkeiten | 6 Typen; Lose brauchen vier Mechanismen (LotDependency, `order_pure`, `lot_slots`, ScheduleAdmission) | `dependency_data.py`, `lot_slots.py`, `lot_handler.py` |
| Semantik in IDs | Auftrag wird per Regex aus der Produkt-ID gelesen; Werker/Werkzeug werden am ID-Präfix erkannt | `lot_handler.py` (`_WR(\d{3})_`), Scheduler, Backend |
| Validierung | Referenzprüfung und vier `assert_*`-Funktionen brechen beim ersten Fehler ab (42 × `raise ValueError`), Meldung oft als Mengendifferenz ohne Pfad; „keine zwei Objekte am selben Ort" ist Pflicht | `production_system_data.py` (`check_cross_field_references`, `validate_configuration`) |
| Planer | der Scheduler nutzt den Matcher nicht (nur `process_id in resource.process_ids`); das Backend schreibt vor jedem Solve eine Modellkopie um | `prodsys_scheduler`, `prodsys-backend` |
| Analyse | Start/Ende werden per Zustandsautomat gepaart, WIP über drei Heuristiken; Auftrags-ID nur am Ereignis „fertig" | `prodsys_analytics` |
| Mining | es gibt nirgends Code, der ein Modell aus Logs ableitet | alle vier Repos |
| Laufzeit | rund 273 simpy-Ereignisse und 41 Logzeilen je fertigem Produkt im einfachsten Beispiel | Benchmark `most_trivial_example` |

Folge in den Kundenmodellen: Die Modellierer bauen um das Modell herum.

| Fall | Was umgangen wurde |
|---|---|
| Spritzguss | 4227 Prozesse für rund 30 Maschinen, weil es keine „Dauer je Ressource für Prozess P" gibt; Kavitäten in `batch_size` versteckt; Werkzeuge als Ressourcen mit Schein-Orten; Platzhalter-Transport nur für die Validierung; Materialverbrauch abgeschaltet; Rüsten nur in der Frühschicht im Backend nachgerechnet |
| Sensormontage | Trays über Lot-Abhängigkeit + `lot_slots` + eigenen Planer; je (Gruppe, Variante, Anlage) ein eigenes Prozessmodell für manuell + automatisch; Verheiratung mit der zweiten Linie nur als Anforderung, kein Modell |
| Sondercontainerbau | Bucht als Ressource, die jeden Gewerke-Prozess anbietet; Gewerke in 8-h-Scheiben zerschnitten; parallele Vorfertigung linearisiert; je Einstiegsschritt ein eigener Produkttyp für Bestand in Arbeit; keine Flächenkapazität |

---

## 3. Anforderungen

### A – Kern und Architektur

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| A1 | Der Kern ist klein und vollständig lesbar | rund 15 000 Zeilen in `prodsys/simulation`, Wissen über Fachbegriffe überall | 5 Tabellen, 1 Regel, 3 Zusätze; Spike-Kern 829 Zeilen inkl. Replay und Auswertung | ✔ |
| A2 | Ein Mechanismus für Bearbeiten, Rüsten, Transport, Wartung | je eigener Handler und Request-Typ | alles ist „Bedarf belegt Pools für eine Dauer" | ✔ |
| A3 | Klare Schichten: Datenmodell → Übersetzer → Tabellen → Kern | Datenmodell und Simulation sind verwoben, Backend schreibt Modelle um | Übersetzer erzeugt Tabellen; Kern, Planer und Prüfer lesen nur Tabellen | ◐ Übersetzer für die Beispielmodelle gebaut (`from_v1.py`) |
| A4 | Zuordnung zur Laufzeit ist ein Nachschlagen | Matching über Klassen-Signaturen und Dummy-Objekte | `elig[op]` ist ein Dict; Wege über vorberechnete Next-Hop-Tabelle | ✔ |
| A5 | Schnell | 1,03 s für 5000 min im einfachsten Beispiel | 0,08 s im gleichen Fall (entspannt), rund 9 Log-Intervalle statt 41 Logzeilen je Produkt | ◐ Verhalten verglichen, siehe 7; im Vergleich braucht v2 rund ein Siebtel der Laufzeit von v1 |
| A6 | Reproduzierbar: gleicher Seed, gleiches Ergebnis | ja | ja, eine Zufallsquelle, stabile Reihenfolge | ✔ |
| A7 | Fachliche Bedeutung steht in Feldern, nicht in IDs | Präfixe `WC_`, `TOOL_`, `WORKER_`, Regex auf Produkt-ID | Token hat `type`, `order`, `qty`; Pools brauchen keine Namenskonvention | ◐ `meta` und stabile Fremdschlüssel im Datenmodell noch zu entwerfen |

### B – Zuordnung: implizit und explizit

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| B1 | Explizite Zeile: diese Ressource, dieser Schritt, dieses Produkt, diese Zeit | nur über einen eigenen Prozess je Kombination | genau eine `Option`-Zeile | ✔ B |
| B2 | Implizit über Fähigkeiten | ja, aber nur zur Laufzeit im Matcher | Übersetzer erzeugt aus Fähigkeiten dieselben Zeilen | ✔ Übersetzer erzeugt die Zeilen aus `capability` |
| B3 | Beide Formen im selben Modell mischbar | nein, zwei Welten | beide enden in derselben Tabelle | ◐ |
| B4 | Dauer je Ressource × Produkt × Schritt | fehlt, daher Prozess-Explosion | Dauer steht an der Zeile | ✔ B |
| B5 | Menge je Zyklus (Kavitäten, Nutzen) | in `batch_size` zweckentfremdet | Dauer ist Funktion der Menge; Kavitäten sind ein Parameter der Zeile | ✔ B |
| B6 | Alternativen je Rolle („einer von diesen Werkern") | starre Pools, Mehrfachqualifikation erzwungen | Belegungsgruppe = Liste alternativer Pools, der nächste freie wird genommen | ✔ C, D, S |
| B7 | Mehrere Einheiten eines Pools (Wartung nimmt die ganze Maschine) | nicht ausdrückbar | `units` am primären Pool; Pools mit `unit` zählen Fläche, Stück oder Paletten des Tokens | ✔ |

### C – Abläufe und Sequenzen

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| C1 | Rüsten vor dem Prozess, mit eigenem Personal | Setup-Handler, Einrichter im Backend nachgerechnet | Rüstzustand (`mode`) + `Setup` mit eigenen Belegungen | ✔ B, E |
| C2 | Reihenfolgeabhängige Rüstzeiten | ja | Tabelle (Pool, von, nach) | ✔ E |
| C3 | Zwei Artikel auf einem Werkzeug ohne Umrüsten | nur über Umwege | Rüstzustand = Werkzeug, nicht Artikel | ✔ B |
| C4 | Phasen an einer Station: manuell, dann automatisch | eigenes Prozessmodell je Variante und Anlage | `phases` an der Zeile, je Phase eigene Helfer | ✔ C, G, S |
| C5 | Werkzeug/Vorrichtung über alle Phasen halten | Ressource mit Schein-Ort | Hilfspool ohne Ort, über den ganzen Schritt gehalten | ✔ S |
| C6 | Nacharbeit und Schleifen | Rework-Handler | `then` fügt Schritte ein | ✔ E |
| C7 | Parallele Vorfertigung und Zusammenführung | Planer verlangt lineare Ketten | eigene Tokens je Zweig, Zusammenführung über `consumes` | ✔ D |
| C8 | Wartung nach Zähler oder Zeit | nicht als Auftrag | Wartung ist ein Service-Token mit Priorität | ✔ B |
| C9 | Allgemeiner Vorranggraph innerhalb eines Tokens | `PrecedenceGraphProcessModel` | Route ist Liste oder Graph (`Token.graph`); Nacharbeit wird in den Graphen eingefügt; `width` erlaubt parallele Arbeit am selben Stück | ✔ Szenario M |

### D – Aufträge, Lose, Material

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| D1 | Ein Betriebsauftrag ist ein Objekt mit Menge | 1,65 Mio. Einzelteile oder Lot-Mechanik | ein Token mit `qty`; 20 900 Teile = 6 Tokens, 18 Kern-Ereignisse | ✔ B |
| D2 | Träger sortenrein (Tray mit 34 Plätzen) | vier Mechanismen | der Tray ist das Token; Puffer zählen Trays | ✔ C |
| D3 | Zusammenbau mit Teilen desselben Auftrags | nur als Anforderung | `consumes` nimmt zuerst Material des eigenen Auftrags | ✔ C, F |
| D4 | Kuppelproduktion, Familienwerkzeug, Nutzentrennen | nicht ausdrückbar | `produces` an der Zeile | ✔ B, E |
| D5 | Materialverbrauch und Bestand | abgeschaltet, weil Mengen fehlen | Bestand ist eine Token-Menge je Typ; Entnahme nach Stück mit Rest; `reorder` löst Nachschub am Meldebestand aus | ✔ Szenarien Q, M, X |
| D6 | Bestand in Arbeit zum Start | eigener Produkttyp je Einstiegsschritt | Token mit Rest-Route und Startplatz | ✔ D |
| D7 | Spät eintreffende Zukaufteile | kein Feld | geplante Freigabe eines Material-Tokens | ✔ D |
| D8 | Hierarchie Auftrag → Kommission → Position | fehlt | Tokens enthalten Tokens | ◐ nur zwei Ebenen gezeigt |
| D9 | Teilmengen, Restmengen, Los teilen und zusammenführen | fehlt | `transfer` (Transferlose), `part` (Rest bleibt im Bestand), Zusammenführen über `consumes` | ✔ Szenario Q |
| D10 | Ausschuss als Menge im Los | nur stückweise | `scrap` je Zeile mindert die Menge des Tokens, Ausschuss steht als Zeile im Log | ✔ Szenario Q |

### E – Fertigungsprinzip und Raum

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| E1 | Fluss- und Baustellenfertigung im selben Modell | Bucht bietet alle Prozesse an | Feld `site`: „bei der Ressource" oder „beim Token" | ✔ D |
| E2 | Produkt bleibt über viele Schritte auf einem Platz | Produkte wandern im Planer | Platz ist eine gehaltene Belegung | ✔ D |
| E3 | Gewerke gehen zum Produkt | nein | bewegliche Pools fahren zum Ort der Arbeit | ✔ D |
| E4 | Positionen von Produkten verschieben sich | nein | Umsetzen ist ein Schritt mit anderem Ort | ◐ gezeigt als Bucht → Kabine → Hof |
| E5 | Flächen- und Hofkapazität | fehlt | Pool mit `unit="area"`, Token mit `size` | ✔ Szenario Q |

### F – Materialfluss

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| F1 | Transport ergibt sich aus Ort ≠ Zielort | eigene Transport-Requests und Routing | abgeleiteter Bedarf, gleiche Regel | ✔ |
| F2 | Welches Transportmittel fährt, entscheidet sich beim Start | frühe Bindung | Transport wartet bei allen geeigneten Mitteln, das erste freie nimmt ihn | ✔ C |
| F3 | Eingangspuffer mit Kapazität | ja | Platz ist Belegung des Transports | ✔ C, E |
| F4 | Ausgangspuffer und Blockieren | ja, eigene Logik | Station bleibt belegt, bis ein Platz frei ist; „blocked" steht im Log | ✔ E |
| F5 | Zwischenspeicher, Sequenzspeicher | Store, aber von Planer und Analyse ungenutzt | Ort mit Plätzen; Reihenfolge der Entnahme ist eine Policy | ✔ F |
| F6 | Verkettete Förderer | Conveyor/LinkTransport | Förderer als Pool mit Teilung und Geschwindigkeit (`conveyor`, `headway`): staut auf oder bleibt stehen | ✔ Szenario L; Weichen und Kurven offen |
| F7 | Transportklasse je Strecke | fehlt | Zeile `move:von>nach` vor `move:typ` vor `move` | ✔ E |
| F8 | Material wird an den Verbauort gebracht, ohne Pufferplatz zu belegen | nein | Bereitstellung geht „ins Token" | ✔ D |

### G – Verfügbarkeit: Kalender, Störungen

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| G1 | Kalender je Ressource und Werker | Werkerkalender fehlt, Planer bekommt Fenster von außen | Verfügbarkeit je Pool, periodische Fenster | ✔ B, D, S |
| G2 | Störung unterbricht Arbeit, danach geht sie weiter | ja | Lauf pausiert, Rest läuft nach Wiederanlauf; Log zeigt „interrupted" | ✔ B, E |
| G3 | Arbeit läuft über Nacht nicht weiter, Automatikphase schon | Gewerke in Tagesscheiben | Lauf pausiert, wenn einer seiner Pools fehlt | ✔ D, S |
| G4 | Nicht unterbrechbare Schritte (Lackieren) | nein | `atomic`: startet nur, wenn es vor Schichtende passt | ✔ D |
| G5 | Rüsten nur in bestimmter Schicht | Nachrechnung im Backend | Kalender des Einrichters | ✔ B |
| G6 | Linienstopp hält alle Stationen an | nein | Linie ist ein Pool, alle Stationen halten ihn | ✔ F |
| G7 | Wartung, Störung, Rüsten als Zustände der Ressource | Zustandsklassen | Zustände werden aus dem Log gerechnet, nicht gespeichert | ✔ |
| G8 | Teilausfall bei Kapazität > 1 | nein | `set_down(pool, grund, units)`, Störungen je Einheit, kleinere Nachtbesetzung | ✔ Szenario V |
| G9 | Werkerwechsel bei Schichtende statt Pause | nein | Kollege aus derselben Belegungsgruppe übernimmt (`handover`) | ✔ Szenario V |

### H – Steuerung, Freigabe, Systeme

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| H1 | Auftragsfreigabe mit WIP-Grenze | nein | WIP-Grenze ist ein Pool, den das Token hält | ✔ E |
| H2 | Push und Pull | Push | `pull`: Token wartet, bis die Station es holt | ✔ F |
| H3 | Steuerungsregeln austauschbar | Control-Policies, in Controller verwoben | `Policy` mit drei Funktionen: `route`, `sequence`, `started` | ✔ F |
| H4 | Plan nachfahren | 158 Zeilen im Controller + ScheduleAdmission | `Replay` ist eine Policy, rund 60 Zeilen | ✔ R |
| H5 | Plan auch unter Störung in gleicher Reihenfolge | fragil | Reihenfolge je Station bleibt, Zeiten verschieben sich | ✔ R |
| H6 | Plan mit festen Startzeiten | „strict timing" im Controller | `strict=True` | ◐ Schritte ohne Belegung sind nicht zeitgebunden |
| H7 | Systeme bilden: Zelle mit Roboter, Maschinen, WIP-Grenze | Compound/SystemResource mit eigenem Handler | Zelle = gehaltener Pool + Unter-Route | ✔ G |
| H8 | Ein Werker für mehrere Zellen | über Abhängigkeiten | gemeinsamer Hilfspool | ✔ G |
| H9 | Getaktete Linie | nein | `takt`: Phasen sind Stationen, alle takten gemeinsam, Linienstopp mit Ursache | ✔ Szenario L; Fließband mit Abdriften offen |

### I – Stufenweises Modellieren (neu)

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| I1 | Ein grobes Modell läuft schon: Routen, Eignung, Zeiten | braucht Orte, Transportprozess, Quellen, Senken, Zeitmodelle | Stufe S0: 4 Pools, 7 Zeilen, 1 Ort | ✔ S |
| I2 | Jede Stufe ist die vorige plus wenige Zeilen | Umbau des Modells | S1–S4 fügen nur hinzu oder verfeinern Zeilen (`refine`) | ✔ S |
| I3 | Keine Platzhalter für Späteres | Schein-Transport, Schein-Orte, Schein-Zeitmodelle | fehlender Aspekt hat ein definiertes Verhalten | ✔ S |
| I4 | Was fehlt, ist eine sichtbare Annahme | unsichtbar | `profile` listet Annahmen: „Transporte brauchen keine Zeit" | ✔ S |
| I5 | Das Modell sagt, welche Fragen es beantworten kann | nein | Zweck-Eignung je Planungsfrage | ◐ vier Zwecke, Regeln noch grob |
| I6 | Ergebnisse der Stufen sind vergleichbar | nein | gleiche Aufträge, gleiche Kennzahlen je Stufe | ✔ S |
| I7 | Stufen als Varianten nebeneinander | ScenarioData, ungenutzt | Stufe = Funktion auf dem Modell | ○ Overlay-Konzept im Datenmodell |
| I8 | Rückweg: Detail wieder zu einer groben Sicht verdichten | nein | noch kein Konzept | ○ |

### J – Validierung und Diagnose (neu)

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| J1 | Alle Befunde auf einmal | Abbruch beim ersten Fehler | `diagnose` liefert eine Liste | ✔ S |
| J2 | Jeder Befund hat Pfad, Meldung in Fabriksprache, Hinweis | Mengendifferenz ohne Pfad | `Finding(severity, code, path, message, hint)` | ✔ S |
| J3 | Schweregrade: läuft nicht / läuft, Ergebnis fraglich / Hinweis | nur Fehler | `error`, `warning`, `info` | ✔ S |
| J4 | Ursache statt Symptome | – | ein Befund je Ursache („nichts bewegt H1: 8 Übergänge betroffen") | ✔ S |
| J5 | Tippfehler erkennen | nein | „meintest du `mill2`?" | ✔ S |
| J6 | Jeder Auftrag ist fertigbar | nur „Prozess existiert irgendwo" | je Auftrag: jeder Schritt hat eine Zeile, jeder Übergang ein Transportmittel | ✔ S |
| J7 | Material hat eine Quelle und reicht | nein | Quelle fehlt = Fehler, Menge zu klein = Warnung | ✔ S |
| J8 | Kalender passen zusammen | nein | „Säge und Bediener sind nie gleichzeitig da" | ✔ S |
| J9 | Nicht unterbrechbarer Schritt passt in eine Schicht | nein | Dauer gegen längstes gemeinsames Fenster | ✔ S |
| J10 | Statische Last gegen Kapazität vor jeder Simulation | nein | erwartete Arbeit je Pool gegen verfügbare Zeit, mit „keine Alternative für …" | ✔ S |
| J11 | Ungenutztes finden | nein | Pools und Zeilen ohne Verwendung | ✔ S |
| J12 | Rüstfamilien ohne Rüstzeit | nein | Warnung | ✔ S |
| J13 | Verklemmungsgefahr: Schleifen mit endlichen Puffern | nein | Graph-Prüfung | ○ |
| J14 | Laufzeit-Diagnose: warum wartet dieses Token | nein | Wartegründe aus den Wartelisten des Kerns | ○ |
| J15 | Prüfung je Zweck: was für Grobplanung reicht, ist für Feinplanung ein Fehler | nein | Zweck als Parameter | ◐ über `profile`, noch nicht in `diagnose` |
| J16 | Maschinenlesbar für Oberfläche und Agenten | nein | Befunde sind Daten mit stabilem Code | ✔ S |
| J17 | Keine Regeln, die das Modellieren behindern | „keine zwei Objekte am selben Ort" | Orte sind optional, mehrere Pools an einem Ort erlaubt | ✔ |

### K – Ereignisse, Analyse, Process Mining

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| K1 | Ein Log-Eintrag ist ein Intervall mit allen Beteiligten | Start- und Ende-Zeilen je Ressource, müssen gepaart werden | `(t0, t1, Aktivität, Schritt, Ort, Token, Typ, Auftrag, Pools, Menge, Info)` | ✔ |
| K2 | Auftrag steht an jeder Zeile | nur an „fertig" | ja | ✔ |
| K3 | Materialfluss ist rückrechenbar | ja, über Heuristiken | Bewegungen sind Intervalle mit Start- und Zielort | ✔ |
| K4 | Zeitanteile je Ressource (Rüsten, Störung, Warten, Blockiert) | Zustandsautomat in der Analyse | Summe der Intervalle je Pool | ✔ |
| K5 | Eignungstabelle aus dem Log ableiten | fehlt | `mine_eligibility`: abgeleitete Zeilen = deklarierte Zeilen | ✔ A, B |
| K6 | Routen und Varianten aus dem Log ableiten | fehlt | `mine_routes`, `mine_flow` (inkl. Nacharbeitsquote) | ✔ D, E, G |
| K7 | Ist-Daten aus BDE/MES im selben Format | Log enthält Ressourcen und Aufträge, die im Modell fehlen | gleiches Format; Abweichung Modell ↔ Log ist ein Befund | ○ nur mit simulierten Logs gezeigt |
| K8 | Rüstmatrix, Kalender, Störverhalten, Puffergrößen ableiten | fehlt | aus Intervallen `setup`, `down`, Belegungsspitzen | ○ |
| K9 | Export in ein Standardformat (OCEL 2.0) | nein | Log ist bereits objektzentriert | ○ |
| K10 | Bestehende Auswertungen laufen weiter | – | Abbildung Intervall-Log → heutige Event-Tabelle | ○ |

### L – Schnittstellen für Planer und Migration

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| L1 | Ein Planer weiß genau, was er lesen muss | je Planer eigene Umschreibung des Modells | Pools (mit Kalender), Optionen (mit Dauer), Rüsttabelle, Tokens (Route, Menge, Termin) | ◐ Tabellen stehen, Vertrag nicht geschrieben |
| L2 | Erwartungswert und Verteilung aus derselben Zeitangabe | Planer rechnet Erwartungswerte selbst | `Time` ist Daten: `expected()` und `draw()`; `Sim(deterministic=True)` | ✔ Szenario T |
| L3 | Ein Plan ist ein Log | Plan wird in Events zurückgeschrieben | Planer liefert Intervalle; `Replay` fährt sie | ✔ R |
| L4 | Simulation prüft einen Plan gegen Störungen | aufwendig | Plan + Störungen = ein Lauf | ✔ R |
| L5 | `ProductionSystemData` bleibt lesbar | – | Übersetzer v1-Modell → Tabellen | ◐ `from_v1.py` für die Beispielmodelle; Abhängigkeiten, Links, Prozessmodelle, Schedule fehlen |
| L6 | Verhalten gegen v1 abgesichert | – | Vergleichsläufe auf den Beispielen | ◐ fünf Beispielmodelle verglichen (`compare_v1.py`), Kundenmodelle nicht |
| L7 | Szenarien und Optimierung | ScenarioData | Änderungen sind Tabellenzeilen | ✔ `scenario.apply`, `diff`, `Scenario` als Datei; die Optimierung selbst nicht |

### M – Geometrie, externe Simulatoren, Live-Zustand (neu)

Grundsatz: Der Kern braucht von der Geometrie zwei Antworten, wie weit es ist und welcher Ort als nächster kommt. Alles andere bereitet diese Antworten vor oder stellt das Log dar. Externe Werkzeuge (Bahnplanung, Robotersimulation, Flottensteuerung, SPS) hängen als Erweiterung an drei Nähten:

| Naht | Frage des Kerns | Wer antwortet |
|---|---|---|
| Anbieter | Wie lange dauert das? Wie kommt das Fahrzeug von A nach B? | Zeitmodell und Wegetabelle (Standard), oder eine Erweiterung: Robotersimulation, Pathfinder, Flottensteuerung |
| Ablauf | die fünf Haken, dazu ein Abgriff „das ist gerade passiert“ | Verkehr auf Kanten, Tray-Regeln, SPS-Verriegelungen |
| Zustand | Wo steht alles zum Zeitpunkt t? | `State` als Daten, gefaltet aus einem Log oder aus Ist-Ereignissen |

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| M1 | Fahrwege fest als Graph vorgeben | Links | `links`, `distances`; die beladene Fahrt läuft abschnittsweise und steht je Abschnitt im Log | ✔ Erweiterung `paths`: Gänge in beide Richtungen oder als Einbahn, Leer- und Lastfahrt abschnittsweise im Log |
| M2 | Fahrwege aus Bodenflächen berechnen (Pathfinder) | `node_link_generation` im Backend | Weg-Anbieter liefert Abschnitte mit Zeiten; einmal vorab als Tabelle oder je Fahrt | ◐ die Naht ist da (Haken `path`, Test mit der Attrappe eines fremden Wegfinders); kein Wegfinder aus Bodenflächen angebunden |
| M3 | Wie sich ein Transport bewegt, steht im Ergebnis | Ereignis mit Start und Ziel | je Abschnitt eine Log-Zeile; die Bahn (Koordinaten über die Zeit) hängt der Anbieter als Anhang an, der Kern liest sie nicht | ✔ je Abschnitt eine Zeile (`von>nach k/n`) mit dem belegten Gang; die Koordinatenbahn als Anhang ist offen |
| M4 | Verkehr auf Kantenebene: Fahrzeuge warten vor einem belegten Abschnitt | nein | Kante als Pool mit Kapazität, einschaltbar je Kante; Erweiterung „Verkehr“ | ✔ `paths` mit `capacity` oder `stretches`: Der Gang ist ein Pool, das Fahrzeug wartet an der Kreuzung und hält dabei nichts. Mit Touren nicht getestet, also Prüffehler |
| M5 | Externe Flottensteuerung oder AGV-Simulation statt eigener Verkehrslogik | nein | derselbe Weg-Anbieter, mit eigenem Zustand; bekommt Start und Ende jeder Fahrt gemeldet | ◐ dieselbe Naht, Test mit der Attrappe einer Flottensteuerung; keine echte angebunden |
| M6 | Dauer aus externer Simulation (Roboter, Bahnplanung) | Zeitmodell fest an der Zeile | Dauer-Anbieter: (Zeile, Phase, Token, gewählte Helfer) → Dauer; vorab als Zeitmodell oder je Aufruf | ◐ Haken `duration`, Test mit der Attrappe einer Robotersimulation; Dauer je Werker und Ofenlauf nach Inhalt sind damit möglich, aber nicht als Spalte |
| M7 | Bewegungsablauf (Gelenkwinkel) für die Darstellung | nein | Clip je Zeile oder Phase in der Szene; beim Abspielen über das Intervall gelegt | ○ |
| M8 | 3D-Platzierung | Koordinaten in 2D | Szene-Tabelle neben dem Modell: Lage, Drehung, Grundfläche, Objekt | ○ |
| M9 | Steuerungslogik (SPS) anbinden | nein | Erweiterung: liest die Ereignisse des Kerns, setzt Freigaben und Verriegelungen, beantwortet „darf starten“ | ◐ Abgriff `happened` und Verriegelung über `may_start`, Test mit Attrappe; kein Schrittbetrieb gegen eine echte Steuerung |
| M10 | Erreichbarkeit und Kollision | nein | nicht in prodsys; das Ergebnis kommt über M2 und M6 herein | außerhalb |
| M11 | Zustand als Daten: Lauf anhalten, speichern, fortsetzen | nein | `State`: Tokens (Ort, Rest-Route, Menge), laufende Arbeit mit Restdauer, Pools (Rüstzustand, Störung seit wann, Position), Bestand | ✔ `snapshot`, `State` als JSON, `start(model, state)`: laufende Arbeit und Transporte mit Restzeit, Störung mit Restdauer, Schicht, Pufferplätze, Bestand, verbautes Material. Was neu beginnt statt weiterzulaufen (Tour, Taktlinie, Band, Batch, Transferlos, Fahrt über Gänge, Graph-Token), steht in `sim.approximations` |
| M12 | Start von jetzt oder von gestern mit aktuellem WIP und Ressourcenzuständen | eigener Produkttyp je Einstiegsschritt | `state_at(model, log, t)` faltet ein Log bis t. Ist-Ereignisse kommen im Log-Format, ein offenes Intervall heißt „läuft noch“ | ◐ `state_at(model, log, t)`, offenes Intervall mit `t1 = None`. Liest Freigaben, Arbeit, Transporte, Verbrauch, Ausschuss, Nacharbeit, Unterbrechung, Störung. Nicht gelesen: Tokens, die im Werk entstehen. Getestet an simulierten Logs und einem handgeschriebenen Ist-Log, nicht an echten Rückmeldedaten |
| M13 | Modell aus Ist-Daten nachführen | – | Mining (K5 bis K8) schreibt Zeilen und `Time(samples=...)` | ○ |
| M14 | Ist-Zustand prüfen | – | Prüfer für `State`: Token an einem Ort ohne Platz, zwei Aufträge auf einer Einheit, unbekannte Ressource | ○ |

Prüfstein für M11: Ein Lauf bis T und ein Lauf, der bei t angehalten, gespeichert und fortgesetzt wird, liefern bei festen Zeiten dasselbe Log. Erfüllt für Arbeit, Transporte und Pufferplätze (`tests/test_state.py`, vier Zeitpunkte); für die Erweiterungen nur über `fork`.

### N – Grundlage für autonome PPS (neu, Bewertung vom 06.12.2026)

Die fünf Tabellen beschreiben das Werk. Für eine Planung und Steuerung, die selbständig läuft, braucht es vier weitere gleichrangige Dinge: den **Zustand** (wo steht alles jetzt), die **Entscheidungen** (was ist wählbar, und wer wählt), das **Ziel** (was ist gut) und das **Log** (was ist passiert oder geplant). Log und Plan gibt es, die anderen drei fehlen.

**Bewertung des Ansatzes gegen dieses Ziel**

| Ziel | Urteil | Begründung |
|---|---|---|
| Viele Anwendungsfälle | gut | Spritzguss, Montage, Baustelle, Netzwerk und Logistik laufen auf denselben Tabellen |
| Auflösungsgrade | nach unten gut, nach oben schwach | Verfeinern geht (Stufen, Werk als Detailmodell). Grobplanung in Zeitscheiben fehlt, ebenso die Zuordnung zwischen grober und feiner Ebene |
| Agenten | gute Basis, nicht fertig | Modell als Daten, Prüfer mit allen Befunden, Wartegründe. Es fehlen Rollen je Spalte, benannte Felder, Ziel |
| Verschiedene PPS-Algorithmen | für Regeln gut, für vorausschauende Planer schwach | Regeln und Plan nachfahren gehen. Ein Optimierer bekommt kein Planungsproblem und kein Ziel |
| Rechenzeit | reicht für Was-wäre-wenn, nicht für Optimierungsschleifen | rund 70 000 Ereignisse je Sekunde in einem Thread, 5- bis 15-mal schneller als v1 |
| Autonome PPS | Fundament passt, Kernstücke fehlen | kein Live-Zustand, kein Ziel, keine Überwachung der Modelltreue |

Richtig und beizubehalten: Modell als Tabellen; alles Belegbare ist ein Pool (das entspricht der Standardform der Ablaufplanung: Ressource mit Kapazität, Alternativen, Vorrang, Rüsten); Log und Plan im selben Format; ein Los ist ein Token.

**Anforderungen**

| ID | Anforderung | Heute | v2 deckt es so ab | Status |
|---|---|---|---|---|
| N1 | Zustand ist eine gleichrangige Tabelle, nicht ein Zusatz | nein | `State` wie in M11 und M12; jede Planung beginnt bei „jetzt“ | ✔ `prodsys2/state.py`, siehe M11 und M12. Ein Prüfer für einen Zustand (M14) fehlt |
| N2 | Von einem Zustand aus mehrere Alternativen rechnen, ohne die Vorgeschichte neu zu simulieren | nein | Zustand kopieren, je Alternative fortsetzen; größter Hebel für die Rechenzeit der Steuerung | ✔ `fork(sim)`: exakte, unabhängige Kopie samt Erweiterungen und Zufallsstrom; Test mit drei Regeln aus einem Zustand. Die Kosten hängen am Bestand, nicht an der Vorgeschichte (65 ms bei 1 000 offenen Tokens) |
| N3 | Jede Spalte hat eine Rolle: Tatsache, Entscheidung oder Annahme | nein | Rolle steht im Schema und im Katalog. Daraus folgt, was ein Planer oder Agent ändern darf, und der Entscheidungsraum eines Algorithmus | ✔ `catalog.ROLES`, `x-role` im Schema, 22 Entscheidungsspalten; ein Test verlangt Rolle und Satz je Spalte |
| N4 | Vollständige Liste der Entscheidungen | Zuordnung, Reihenfolge, Helfer, Tour | dazu Freigabe, Losgröße und Losteilung, Rüstzeitpunkt, Unterbrechung, Wartungszeitpunkt, Schicht und Überstunden, Batch-Zusammenstellung. Jede kommt aus Regel (Daten), Plan oder Agent | ◐ `decisions.py` führt elf Entscheidungen mit Regelfamilien und Spalten; `space(model)` gibt jede Wahl eines Modells als Szenario-Pfad. Neu als Regeln: Freigabe (`release`: sofort, CONWIP, Arbeitsvorrat am Engpass, Vorlauf vor Termin), Los (`lot`: ganz, nach Größe, in Teile), Unterbrechung (`preempt`). Offen: Überstunden als Regel, Lose zusammenführen, Wahl des Fahrzeugs als Daten |
| N5 | Ziel als Daten | Termin und Priorität am Token | Kosten (Rüsten, Bestand, Verspätung, Personal), Gewichte, Servicegrade. Kennzahlen werden für Plan und Ist aus demselben Log gleich gerechnet | ✓ `Model.goal` (Kosten, Zielwerte, Horizont) steht in der Modelldatei; `goal.kpis`, `evaluate`, `rank` rechnen aus jedem Log: Lauf, Plan, Ist, auch aus einem laufenden Lauf |
| N6 | Planungssicht ohne Simulation | nein; die Ablauflogik der Erweiterungen steckt in Code | Export als Planungsproblem: Vorgänge, Alternativen, Ressourcen, Rüsten, Kalender, Vorrang, Puffer. Jede Erweiterung gibt ihre Wirkung als Daten an oder meldet „nur simulierbar“ | ○ |
| N7 | Ein zweiter Abnehmer beweist N6 | Planer liest das v1-Modell über eigene Umschreibung | ein bestehender Planer liest die Tabellen direkt und liefert einen Plan im Log-Format zurück | ○ |
| N8 | Echte Zeit | Minuten als Zahl, Kalender als wiederkehrendes Muster | Datum und Zeitzone, Kalender mit Ausnahmen (Feiertag, Sonderschicht), Zeiteinheit ausdrücklich | ◐ `time_unit` am Modell |
| N9 | Modelltreue ist eine Kennzahl | Mining nur an simulierten Logs | Vergleich zweier Logs (Plan gegen Ist, Simulation gegen Ist) je Schritt, Ressource und Auftrag; Abweichung läuft mit | ○ |
| N10 | Benannte Felder statt Positionslisten | `batch=(3, 5, "order", 25)`, `departs=(300,)`, `consumes`, `phases` | benannte Felder im Modell und in der Datei. Vor dem Festschreiben des Schemas entscheiden | ✔ benannte Felder in der Datei für `batch`, `departs`, `window`, `consumes`, `produces`, `phases`, `branch` und Kalenderfenster. Der Leser nimmt beide Formen, der Kern rechnet mit Tupeln |
| N11 | Nicht getestete Kombinationen lehnt der Prüfer ab | Warnung („Takt mit Transferlos ist nicht definiert“) | Matrix der Kombinationen von Erweiterungen: getestet oder Fehler | ✔ `extensions.TESTED`: zwei Erweiterungen auf demselben Pool oder derselben Zeile sind ein Prüffehler, bis ein Test die Kombination nennt. Getestet ist Wege mit Tour |
| N12 | Regeln als Daten sind der Normalfall, Code die gekennzeichnete Ausnahme | `Rules` und `Policy` nebeneinander | ein Modell mit Code-Regel ist als „nicht übertragbar“ markiert: nicht in der Datei, nicht für einen schnellen Kern, nicht für N6 | ✔ `validate.code_in(sim)` nennt Code-Regeln und `Option.then`. Regeln mit Parametern sind Daten; `weighted` deckt die üblichen Gewichtungen ohne Code |
| N13 | Lange Warteschlangen kosten nicht quadratisch | jede Ankunft bietet die ganze Schlange neu an: 3 000 wartende Tokens brauchen 2 s | nur anbieten, was starten kann; Reihenfolge nicht bei jedem Ereignis neu sortieren | ✓ eine Ankunft an einer Schlange, die nicht starten kann, wird allein angeboten; die Schlange bleibt in der Reihenfolge ihrer Regel sortiert; ein Durchgang überspringt Aufträge, denen derselbe Pool fehlt. 10 000 Wartende: Aufstauen 0,04 s, Ablaufen 0,1 s, zwei Maschinen mit einem Werker 0,14 s statt 28 s. Einzeln gefragt wird weiter bei spät gebundenen Aufträgen, Transporten, Material, in Modellen mit Erweiterungen und bei Regeln nach Fahrzeugposition |
| N14 | Viele Läufe parallel, Ergebnis mit Streuung | ein Lauf je Aufruf | Experimente: Modell, Zustand, Änderungen, Seeds; Läufe in mehreren Prozessen; Kennzahl mit Vertrauensbereich; getrennte Zufallsströme | ○ |
| N15 | Log skaliert | Liste im Speicher | Ablage in Spaltenform, wahlweise fortlaufend geschrieben; Detailgrad wählbar | ○ |
| N16 | Leistung ist getestet | Einzelmessungen | feste Lastfälle mit Schranke als Test (Ereignisse je Sekunde, großes Modell, lange Schlange) | ◐ `tests/test_scale.py`: Aufstauen, Ablaufen, zwei Maschinen mit einem Werker und gemischte Arbeiten mit Schranke in Versuchen je Token und in Zeit. Ereignisse je Sekunde und großes Modell fehlen |
| N17 | Invarianten des Logs | einzelne Tests | Prüfer für jedes Log: kein Pool über Kapazität, kein Token an zwei Orten, Mengen bleiben erhalten. Läuft in jedem Test mit | ✓ `audit.py` läuft in jedem Test auf jeder gebauten Simulation: Intervalle, Pool über Kapazität, Token an zwei Orten, Pool-Zustand, Mengenbilanz je Token-Typ (Abschnitt 10) |
| N18 | Grobplanung auf denselben Tabellen | nein | Zeitscheiben statt Ereignisse; Zuordnung zwischen grober und feiner Ebene, damit ein Grobplan den Feinplan begrenzt | ○ |
| N19 | Formate sind der Vertrag | `prodsys2/1` für das Modell | Versionen und Umstellungsregel für Modell, Zustand, Plan, Log und Ziel. Der Kern ist offen, Planung kann außerhalb liegen | ◐ `prodsys2/1` für das Modell, `prodsys2.state/1` für den Zustand, JSON Schema erzeugt; keine Umstellungsregel |
| N20 | Herkunft je Wert | Annahmen in den Stufen | Stammdaten, gemessen oder angenommen, mit Zeitpunkt und Sicherheit | ◐ |
| N21 | Bedarfsseite | Aufträge, Stückliste über `consumes`, Meldebestand | Nettobedarf über die Zeit, Lieferzeit mit Streuung, Zuordnung Kundenauftrag zu Fertigungsauftrag über mehrere Ebenen | ◐ |

**Reihenfolge**

1. Zustand mit Fortsetzen und Verzweigen (N1, N2, M11, M12).
2. Rollen je Spalte, Liste der Entscheidungen, Ziel als Daten (N3, N4, N5). N10 gehört davor entschieden, weil es das Schema ändert.
3. Planungssicht, bewiesen an einem zweiten Abnehmer (N6, N7).
4. Ein Kundenfall gegen echte Rückmeldedaten (N9, zusammen mit den Tray-Regeln).
5. Rechenzeit (N13 bis N16).

Geometrie in 3D, Robotik und SPS (M7 bis M9) stehen hinter diesen fünf, weil sie die Grundlage nicht beweisen. N17 ist billig und kann sofort mitlaufen.

---

## 4. Challenge nach Anwendungsfall

Alle Szenarien laufen auf demselben Kern. Start: `python scenarios.py ABCDEFGR`.

| Szenario | Was gezeigt ist | Ergebnis |
|---|---|---|
| **A** Werkstatt | 2 Maschinen mit Rüsten, 1 FTS (wie `most_trivial_example`) | abgeleitete Eignungstabelle = deklarierte |
| **B** Spritzguss | Aufträge als Lose, Zeit je Maschine × Artikel, Werkzeug als Pool, Familienwerkzeug, Einrichter nur Frühschicht, Störung im Los, Werkzeugwartung nach Zähler | 6 Aufträge, 20 900 Teile, 18 Kern-Ereignisse; Los wird bei Störung geteilt (45→200, 290→1010); nächste Rüstvorgänge erst zur Frühschicht |
| **C** Sensormontage | sortenreine Trays, Tray-Plätze, manuell + automatisch, Verheiratung mit zweiter Linie | 12 Trays, 72 Tray-Transporte statt 2448 Stück-Transporte; jedes Tray trifft die Optik seines Auftrags |
| **D** Sondercontainerbau | Bucht über den ganzen Bau gehalten, parallele Vorfertigung, Gewerke gehen hin, eine Schicht, Lack nicht unterbrechbar, Container schon in Arbeit, Dach kommt spät | 5 Container in 15,3 Tagen, jeder auf einer Bucht, keine Arbeit außerhalb der Schicht, Lack nie unterbrochen |
| **E** Elektronik | SMT-Linie auf Förderern, Blockieren, WIP-Grenze, reihenfolgeabhängiges Rüsten, Störungen, AOI-Nacharbeit, Nutzentrennen | 110 Nutzen → 880 Platinen; WIP nie über 10; Drucker 11 % blockiert; Nacharbeit 2,7 % |
| **F** Automotive | Farbblöcke im Lack, Karosseriespeicher, Sequenz an der Linie, getaktete Montage, Sitze in Sequenz, Bandstopp | 60 Fahrzeuge; Sequenzbrüche an der Linie 9 → 1 mit Speicher-Policy; keine Stationsarbeit während Bandstopp |
| **G** Zelle | zwei Zellen (Roboter + Maschinen + WIP-Grenze), ein Werker für beide | 80 Teile; WIP in Zelle nie über Grenze; Werker 25 % Messen |
| **R** Plan nachfahren | Log eines Laufs als Plan des nächsten | exakt reproduziert (226 Intervalle); unter 90 min Störung gleiche Reihenfolge auf jeder Station |

Ressourcen-Zustandsautomat: Er wird nicht modelliert, er fällt aus dem Log.
Beispiel Bestücker in E: Bearbeiten 59 %, Rüsten 25 %, frei 15 %, Störung 1 %.

---

## 5. Stufenweises Modell

Ein Fall (Gehäuse: Sägen → Fräsen → Montieren → Versand, 8 Aufträge als Lose), fünf Stufen.
Start: `python stages.py`.

| Stufe | kommt dazu | Modellgröße | alle Aufträge fertig nach | termingerecht | noch angenommen |
|---|---|---|---|---|---|
| S0 grob | Routen, Eignung, Zeiten | 4 Pools, 7 Zeilen, 1 Ort | 15,3 h | 8/8 | kein Rüsten, ein Ort, kein Transport, niemand nötig, Puffer unbegrenzt, 24 h, keine Störung |
| S1 | Rüstfamilien, eine Vorrichtung | +1 Pool, 2 Rüstzeilen | 17,1 h | 8/8 | ein Ort, kein Transport, Puffer unbegrenzt, 24 h, keine Störung |
| S2 | Layout, Stapler | +1 Pool, +1 Zeile, 7 Orte | 17,4 h | 8/8 | Puffer unbegrenzt, 24 h, keine Störung |
| S3 | Bediener, Monteure, manuelle Phase | +4 Pools | 17,3 h | 8/8 | Puffer unbegrenzt, 24 h, keine Störung |
| S4 | Pufferplätze, Schichten, Störungen | +3 Pools, 5 Kalender | 31,1 h | 2/8 | nichts |

Was die Stufen zeigen:

- S0 läuft mit sieben Zeilen und beantwortet die Kapazitätsfrage.
- S1 zeigt, dass die Vorrichtung zu 71 % belegt ist und die zweite Fräse mehr trägt.
- S4 zeigt den eigentlichen Engpass: Die Monteure arbeiten nur in der Frühschicht.
  Die statische Prüfung meldet das vor dem Lauf (erwartete Arbeit 450 min bei 480 min verfügbar, 94 %).
- Keine Stufe ändert Zeilen der vorigen Stufe von Hand; Verfeinerungen laufen über `refine`.

---

## 6. Validierung: Beispiel

Dasselbe S4-Modell mit neun typischen Fehlern. Ein Aufruf, alle Befunde:

| Schwere | Code | Pfad | Meldung | Hinweis |
|---|---|---|---|---|
| Fehler | POOL-UNKNOWN | `options[mill:H2 @ mil2]` | belegt `mil2`, das ist kein Pool | meintest du `mill2`? |
| Fehler | PLACE-UNKNOWN | `places[celll]` | wird benutzt, hat keine Koordinaten | in `places` ergänzen |
| Fehler | OP-NO-OPTION | `orders[BA9].route[2]` | nichts kann `asemble`: 1 Auftrag (40 Teile) wird nie fertig | meintest du `assemble`? |
| Fehler | MATERIAL-NO-SOURCE | `options[assemble @ bench].consumes` | braucht `sealkit`, weder im Bestand noch erzeugt | Bestand oder erzeugende Zeile ergänzen |
| Fehler | NO-MOVER | `options[move:H1]` | nichts bewegt `H1`: 8 Übergänge unmöglich, zuerst store → saw | Transport-Zeile ergänzen oder Stationen an einen Ort |
| Fehler | NEVER-TOGETHER | `options[saw @ saw]` | Säge arbeitet 16–24 Uhr, Bediener 0–16 Uhr: Arbeit kann nie starten | Kalender angleichen |
| Fehler | ATOMIC-NEVER-FITS | `options[anneal @ mill2]` | nicht unterbrechbar, 600 min, längste gemeinsame Schicht 480 min | Schritt teilen oder Schicht verlängern |
| Warnung | SETUP-FREE | `setups[mill2]` | wechselt zwischen H1 und H2 ohne Rüstzeit | Rüstzeile ergänzen |
| Warnung | OVERLOAD | `pools[as1]` | 1065 min Arbeit, 480 min verfügbar (222 %); keine Alternative für `anneal` | Kapazität, Kalender, Alternative oder Termin |
| Hinweis | POOL-UNUSED | `pools[forklift]` | keine Zeile belegt ihn | entfernen oder Zeilen ergänzen |
| Hinweis | ROW-UNUSED | `options[wash @ deburr_cell]` | keine Route enthält den Schritt | – |

v1 würde beim ersten dieser Fehler abbrechen, die meisten davon gar nicht finden und einige erst als Absturz oder Stillstand in der Simulation zeigen.

---

## 7. Stand nach dem Review

### Entscheidungen aus dem Review

| Frage | Entscheidung |
|---|---|
| Stufen | die fünf Stufen passen |
| Planungsfragen | prodsys v2 ist Modell und Simulation. Planungsalgorithmen kommen später oder liegen außerhalb |
| Datenmodell | darf brechen, wenn es den Übersetzer gibt. Das v1-Modell kann über den Übersetzer als zweite Eingabeform bleiben |
| Verhalten gegen v1 | plausibel und erklärt genügt |
| Mengen | Teilmengen, Ausschuss und Fläche sind Pflicht |
| Logistik | Touren und Ladekapazität sind Pflicht |
| Vorranggraph | mehrstufige Montage und Demontage mit Vorranggraph muss möglich sein |

### Was dazugekommen ist

Der Kern hat keine neuen Begriffe bekommen. Jeder Punkt ist eine Spalte in den fünf Tabellen.

| Punkt | Spalte | Gezeigt in | Ergebnis |
|---|---|---|---|
| Zeitmodelle als Daten | `Time(mean, piece, dist, sd, cv, samples, batch)`, `Sim(deterministic=True)` | T | dasselbe Modell: deterministisch 15,4 min Durchlaufzeit, stochastisch im Mittel 33,1 min |
| Transferlose | `Option.transfer` | Q | 400 Stück fertig nach 242 statt 279 min |
| Ausschuss im Los | `Option.scrap` | Q | 388 gut, 12 Ausschuss |
| Restmengen | `consumes` mit Einheit `piece` oder `each` | Q, M, X | Rolle mit Rest im Bestand |
| Fläche, Stück, Paletten als Kapazität | `Pool.unit`, `Token.size` | Q | Fläche höchstens 4,7 von 6 m² |
| Späte Bindung von Schritten | alle Zeilen eines Schritts mit `pull` | B | 12,6 statt 13,0 min Durchlaufzeit |
| Teilausfall | `set_down(..., units)`, `breakdowns(..., units)` | V | 1 536 statt 1 163 Teile gegenüber Gesamtausfall |
| Werkerwechsel | `Sim(handover=...)` | V | 10-Stunden-Auftrag fertig nach 16,7 statt 32,7 h |
| Schichtstärke | `shifts(..., units)` | V | 5,9 Prüfungen je Stunde am Tag, 2,2 in der Nacht |
| Laden von Fahrzeugen | `every(..., minutes)` | V | 10 Ladungen, 17 % der Zeit |
| Anfahren nach Störung | `breakdowns(..., cold=True)` | V | 4 Störungen, 5 Anfahrvorgänge |
| Störung eines Prozesses | Hilfspool in den Zeilen des Prozesses | V | Maschine bohrt weiter, während der Schleifkopf steht |
| Getaktete Linie | `Option.takt` | L | 56 statt 60 Karossen je Stunde, Stopps mit Ursache |
| Förderer | `Pool.conveyor`, `Pool.headway` | L | Rückstau bis in die Linie, Reihenfolge bleibt |
| Vorranggraph | `Token.graph`, `Token.width` | M | 24 Sensoren in 8 Montagefolgen; Graph aus dem Log zurückgewonnen |
| Rework als Daten | `Option.branch` | M, E | fügt Schritte in Liste oder Graph ein |
| Touren und Ladekapazität | `Pool.load`, `Policy.bundle`, `Policy.stops` | X | LKW 176 statt 198 h beladen, 128 statt 163 h leer |
| Meldebestand | `Sim.reorder` | M, X | 8 Nachschub-Lieferungen |
| Werk im Detail | `Sim(regions=...)`, Zeilen `move@region` | X | Werk A als Pool oder als Detailmodell, Netzwerk außen unverändert |
| Materialherkunft | Log-Zeile `consume` | alle | welches Material ging in welches Token |

### Zweige als Tokens und Vorranggraph

Das sind zwei verschiedene Dinge, und beide sind da.

- **Zweige als eigene Tokens** bilden die Stückliste ab. Gehäuse, Platine und Optik sind eigene Tokens mit eigener Fertigungsfolge, Anlieferung und Puffer. Ein Montageschritt verbraucht sie. Das geht über beliebig viele Stufen.
- **Der Vorranggraph** regelt die Reihenfolge an einem Stück. Der Graph sagt, was vor was fertig sein muss. Der Kern startet, was erlaubt ist, und die Regel wählt Schritt und Ressource zusammen. Mit `width` dürfen mehrere Schritte gleichzeitig am selben Stück laufen.

Szenario M zeigt beides zusammen. Demontage läuft über `produces` und `split` (Szenario E).

### Verhalten gegen v1

`tools/compare_v1.py` lässt dieselbe Modelldatei in v1 und, übersetzt, in v2 laufen: 5 Zufallsstarts, 5 000 Minuten. Die Tabelle zeigt den ersten Stand mit fünf Modellen. Der aktuelle Vergleich über 18 Modelle steht in Abschnitt 8.

| Modell | Ausstoß | Durchlaufzeit | größte Abweichung eines Zeitanteils |
|---|---|---|---|
| conwip | −0 % | +0 % | 0,3 Prozentpunkte |
| most trivial | −1 % / +1 % | −6 % / −5 % | 1,1 |
| base configuration | −2 % / +1 % | +6 % / +8 % | 0,2 |
| example configuration | −10 % bis +1 % | −14 % bis −16 % | 4,4 |
| control configuration (Graph-Produkt) | −11 % bis −1 % | −9 % bis −12 % | 8,9 |

Die Abweichungen im Ausstoß liegen innerhalb der Streuung von v1 über die Zufallsstarts. Was der Vergleich gefunden hat:

1. **Ursache der doppelten Stückzahl im gesättigten Beispiel.** Der Spike ließ an Maschinen mit mehreren Plätzen Aufträge überholen, die kein Rüsten brauchten, und arbeitete während des Rüstens auf dem zweiten Platz weiter. Beides ist korrigiert: Die Reihenfolge gehört der Regel, und eine Maschine, die rüstet, arbeitet nicht.
2. **v1 misst Wege zwischen Puffern**, nicht zwischen Ressourcen. Der Übersetzer nimmt den Ort des Eingangspuffers.
3. **Rest.** v2 gibt einen Transport dem ersten freien Fahrzeug, v1 legt das Fahrzeug bei der Anfrage fest. „Kürzeste Schlange“ zählt in v2 auch, was unterwegs und in Arbeit ist. Das erklärt die kürzere Durchlaufzeit bei den beiden Modellen mit zwei Fahrzeugen. Nachgewiesen ist es nicht einzeln.
4. **Vier Beispieldateien laufen in v1 selbst nicht** oder liefern nichts: `base_scenario.json`, `tutorials/.../control_configuration.json`, `system_resource_with_robot_example.json`, `link_transport_conveyor_with_model_layout_example.json`.

Laufzeit: v2 braucht rund ein Siebtel der Zeit und ein Viertel der Ereignisse.

### Was weiter offen ist

Die Liste ist in Abschnitt 8 fortgeschrieben.

---

## 8. Stand nach der zweiten Runde

### Aufbau des Codes

Aus sieben Dateien ist ein Paket geworden. Der Kern ist klein, alles andere hängt an ihm.

| Teil | Inhalt | Zeilen |
|---|---|---|
| `prodsys2/tables.py`, `time.py`, `runtime.py` | die Spalten: Pool, Option, Setup, Token, Time, Demand, Run | 250 |
| `prodsys2/kernel.py` | Ereignisschleife und die Regel | 630 |
| `prodsys2/availability.py`, `material.py`, `routing.py`, `arrivals.py` | vier Mixins des Kerns | 460 |
| `prodsys2/policy.py`, `rules.py` | Entscheidungen als Klasse oder als Daten | 250 |
| `prodsys2/extensions/` | Taktlinie, Förderer, Tour, Batch über fünf Haken | 500 |
| `prodsys2/model.py`, `validate.py`, `explain.py` | Modell als Datei, Prüfer, Wartegründe | 900 |
| `prodsys2/analysis.py`, `layout.py` | Auswertung, Mining, Wege | 180 |
| `prodsys2/v1/` | Übersetzer aus v1, Ereignistabelle nach v1 | 850 |
| `tests/` | 108 Tests, 1,5 Sekunden | 1 100 |

**Erweiterungen.** Eine Ablauflogik, die mehr ist als eine Spalte, ist eine Datei in `extensions/`. Der Kern stellt ihr fünf Fragen: darf das starten, wird der Platz am Ziel später belegt, es ist gestartet, eine Phase ist fertig, ein Transport ist am Ziel. Eine Erweiterung beantwortet nur, was sie betrifft, und schaltet sich über eine Spalte ein. Der Test `test_a_new_flow_logic_is_an_extension_not_a_kernel_change` zeigt eine neue Logik in 15 Zeilen ohne Änderung am Kern.

**Modell als Datei.** `Model` hält alle Tabellen samt Kalendern, Störungen, Quellen, Aufträgen, Bestand und Regeln. `model.write("werk.json")` schreibt nur, was vom Standard abweicht. Code kann nicht in die Datei.

**Regeln als Daten.** `rules = {"route": {...}, "sequence": {...}, "bundle": ..., "stops": ..., "helper": ...}`. Eine Regel ändern heißt ein Wort ändern.

### Was dazugekommen ist

| Punkt | Spalte oder Regel | Test |
|---|---|---|
| Batch: Ofen, Tray | `Option.batch = (min, max[, "order"[, Geduld]])` | drei Tokens zusammen, wartet auf Mindestfüllung, startet nach Geduld, mischt keine Aufträge |
| Zeitfenster | `Token.window`, Log-Zeilen `waiting` und `late` | LKW wartet an der Rampe oder liefert verspätet |
| Halte-Reihenfolge | Regel `stops`: `nearest`, `closing_window` | liefert zuerst, wo das Fenster zuerst schließt |
| Fahrplan | `Pool.departs = (Periode[, Versatz])` | Milkrun fährt alle 300 Minuten und nimmt mit, was sich gesammelt hat |
| Ladung zählen | `Pool.load` mit `tokens` oder `qty` | Tray mit 34 Plätzen |
| Wegetabelle | `Sim(distances=...)`, `metric="euclidean"` | Straßenentfernung statt Luftlinie |
| Helferwahl | Regel `helper`: `nearest`, `first`, `least_used` | verteilt Arbeit auf zwei Werker |
| Kampagnen | Reihenfolgeregel `same_mode` | zwei statt sechs Rüstvorgänge |
| Liefertermin | `Token.due`, Reihenfolgeregel `edd` | |
| Wartegrund | `explain.waiting(sim)` | „wartet auf Werker“, „Puffer voll“ |
| Prüfer | neun Prüfgruppen auf dem `Model`, 34 geprüfte Fehlerbilder | Takt gegen Plätze, Ladung gegen Größe, Zyklus im Graphen, Batch, Fahrplan, Regelnamen |

### Übersetzer aus v1

`prodsys2.v1.to_model(psd)` liefert ein `Model` und eine Liste von Hinweisen, was wie übersetzt und was weggelassen wurde.

| v1 | v2 |
|---|---|
| Ressourcen-Abhängigkeit (Werker) | weitere Belegungsgruppe der Zeile |
| Prozess-Abhängigkeit | Gruppe aller Ressourcen, die den Prozess anbieten |
| Werkzeug (Primitive mit Lager) | Pool je Werkzeugtyp oder Bestand |
| Montage-Abhängigkeit | `consumes` |
| Los, Transportlos | `batch`, Ladung des Fahrzeugs, Regel `same_order` bei sortenreinen Losen |
| Links | Wegetabelle über die kürzesten Wege |
| Prozessmodell an einer Ressource, Varianten je Ressource | eine Zeile mit Phasen |
| Prozessmodell im Produkt | Route oder Vorranggraph |
| Schichtmodell als Zeitmodell | Kalender |
| Schedule | Aufträge mit Freigabezeit, und `plan(psd)` als Plan zum Nachfahren |
| Auftragsquelle, Aufträge | Aufträge, wahlweise ein Token je Auftragsposition (`order_lots=True`) |

Nicht übersetzt: Zellen (SystemResource), Lade- und Entladeprozesse als eigene Zustände, die Tray-Regeln (ein Los hält seinen Pufferplatz, Losgröße je Verbindung mit Mindestmenge, Werker je Los).

### Verhalten gegen v1, 18 Modelle

Fünf Modelldateien und 13 Beispielskripte, je 5 Zufallsstarts über 5 000 Minuten. Alle 18 übersetzen ohne Fehler im Prüfer.

| Modell | Ausstoß | Durchlaufzeit | größte Abweichung eines Zeitanteils (Prozentpunkte) | v2 schneller |
|---|---|---|---|---|
| conwip | −0 % | +0 % | 0,3 | 9× |
| most trivial | −1 % bis +1 % | −6 % bis −5 % | 1,1 | 7× |
| base configuration | −2 % bis +1 % | +2 % bis +5 % | 0,5 | 8× |
| example configuration | −9 % bis −6 % | −19 % bis −15 % | 6,4 | 9× |
| control configuration (Graph-Produkt) | −7 % bis −3 % | −18 % bis −14 % | 8,4 | 8× |
| order source | +0 % | −25 % bis −11 % | 34,5 | 8× |
| shift calendar | +4 % bis +9 % | −3 % bis −1 % | 1,1 | 6× |
| rework | −0 % | −1 % | 29,6 | 12× |
| worker and resource dependency | −1 % bis +1 % | −3 % bis −1 % | 0,9 | 9× |
| assembly | Endprodukt +0 % | Endprodukt +36 % | 3,9 | 7× |
| assembly with worker | Endprodukt +6 % | −62 % bis +38 % | 4,7 | 4× |
| lots and workpiece carrier | −0 % | +3 % | 7,3 | 6× |
| workpiece carrier | −0 % | −26 % | 47,1 | 15× |
| link transport | +0 % | −0 % | 1,1 | 10× |
| link transport with capabilities | +28 % bis +41 % | −71 % bis −69 % | 19,6 | 10× |
| AGV charging | −12 % bis −11 % | +353 % | 6,4 | 5× |
| process model with lots | beide fast ohne Ausstoß | | | |
| ports with capacity | beide ohne Ausstoß | | | v2 4× langsamer |

Einordnung:

- **Zwölf Modelle** liegen im Ausstoß innerhalb von 10 %, acht davon innerhalb von 2 %.
- **Montage.** v1 zählt verbaute Komponenten als Ausstoß, in v2 enden sie im Elternteil. Das Endprodukt stimmt.
- **Große Zeitanteil-Abweichungen bei gleichem Ausstoß** (order source, rework, workpiece carrier) betreffen Transport und Hilfsmittel: v1 bucht Lade- und Wartezustände, die v2 nicht als eigenen Zustand führt. Einzeln nachgewiesen ist das nicht.
- **AGV charging und link transport with capabilities** weichen deutlich ab. Die Ursache ist nicht geklärt. Vermutung: Laden nach Betriebszeit statt nach Ladestand, und die Fahrzeugwahl bei mehreren Fahrzeugen.
- **Zwei Modelle bleiben in beiden Kernen stecken.** Bei „ports with capacity“ ist v2 dabei langsam, siehe Challenge.

### Kundenmodelle

Die Modelle bleiben lokal. Hier stehen nur Größen und Ergebnisse.

| Fall | Größe | Ergebnis |
|---|---|---|
| Sensormontage | 71 Pools, 457 Zeilen, 4 160 Wege, 40 Aufträge mit 301 Produkten | übersetzt ohne Prüffehler, alle Produkte werden fertig. Arbeitsstunden je Station gleich v1 (10,3 und 10,3 h, 8,4 und 8,4 h). Gesamtdauer 16 h statt 28 bis 30 h in v1, weil die Tray-Regeln fehlen: Der Engpass ist in v2 zu 91 % belegt, in v1 zu 56 % |
| Sondercontainerbau | 24 Ressourcen, 16 Aufträge, Schichtkalender, Montage mit Lagerteilen | übersetzt ohne Prüffehler. Ohne den Plan der Plattform stauen sich alle Aufträge am ersten Montageplatz. v1 läuft die Datei lokal nicht, also kein Vergleich |
| Spritzguss | 1 044 Pools, 5 106 Zeilen, 2 370 Produkte, 251 Auftragslose mit 1,6 Mio. Stück | in 0,5 s übersetzt, ohne Prüffehler, alle Lose werden fertig. Der Export hat keine Quellen und Senken und gemischte Zeiteinheiten, also kein Vergleich |

Der wichtigste Befund: Zeiten, Varianten, Phasen und Qualifikationen kommen richtig an. Was fehlt, ist die Flusssteuerung über Trays.

### Challenge: was noch nicht geht

`examples/challenge.py` baut je Fall das kleinste Werk, lässt es laufen und misst.

| Fall | Urteil | Was passiert |
|---|---|---|
| Eilauftrag unterbricht laufenden Auftrag | fehlt | Priorität sortiert die Schlange, sie unterbricht nicht |
| Höchste Liegezeit zwischen zwei Schritten | fehlt | nichts begrenzt die Wartezeit, der Verstoß steht nur im Log |
| Werker mit unterschiedlicher Leistung | Umweg | Dauer hängt an der Zeile, nicht am Helfer: eine Zeile je Werker |
| Alternative Arbeitspläne | Umweg | zweite Zeile mit `expand`; die Wahl schaut nur auf den ersten Schritt |
| Fahrzeuge blockieren sich im Gang | fehlt | ein Weg hat eine Länge, keine Kapazität |
| Ofenlauf dauert so lang wie das längste Rezept | fehlt | ein Batch entsteht je Zeile, die Dauer kommt vom ersten Token |
| Tausende wartende Tokens vor einer stehenden Maschine | langsam | jede Ankunft bietet der Maschine die ganze Schlange neu an: 3 000 Tokens brauchen 2 s |

Dazu aus den Kundenmodellen und dem Vergleich: Tray-Regeln, Zellen, Laden nach Ladestand, Zusammenführen von Restlosen, Mindesthaltbarkeit, Lernkurven.

**Was sich lohnt mitzunehmen, in dieser Reihenfolge**

1. **Tray-Regeln.** Größter Unterschied zum Kundenfall. Ein Los hält einen Pufferplatz, bis sein letztes Stück weg ist. Passt als Erweiterung.
2. **Schlange nicht jedes Mal ganz anbieten.** Kleine Änderung im Kern, nötig für große und für verklemmte Modelle.
3. **Unterbrechung durch Eilauftrag oder Wartung.** Braucht einen Eingriff im Kern (ein Lauf gibt seine Ressource vorübergehend ab). Die Mechanik gibt es schon für Störungen.
4. **Dauer abhängig vom Helfer und vom Batch-Inhalt.** Eine Stelle im Kern, an der die Dauer gezogen wird.
5. **Höchste Liegezeit.** Als Erweiterung: Nach Ablauf wird Nacharbeit eingefügt oder verschrottet.
6. **Wege mit Kapazität.** Nur wenn Fahrzeugverkehr wirklich Thema wird. Ein Gang wird dann ein Pool.
7. **Szenario als Basis plus Zeilenänderungen.** Kein Simulationsthema, aber die Form, in der ein Agent oder ein Optimierer Varianten beschreibt.

### Frontend und Backend

Gemeinsamer Vertrag aller Systeme um prodsys sind heute zwei Dinge: das v1-Modell `ProductionSystemData` und die Ereignistabelle mit ihren Spalten und Zustandsnamen. Beide Enden gibt es jetzt als Brücke:

```
v1-Modell  →  to_model  →  v2-Kern  →  to_frame  →  v1-Ereignistabelle
```

Der Test `test_v1_post_processor_reads_the_v2_run` gibt die Tabelle eines v2-Laufs in den v1-PostProcessor. Ausstoß und Zeitanteile (Bearbeiten, Rüsten) sind gleich den Werten aus dem v2-Log.

| System | Hängt an v1 über | Mit der Brücke | Erst für das Tabellenmodell nötig |
|---|---|---|---|
| Frontend | TypeScript-Typen aus der OpenAPI des Backends, Formulare je v1-Entität, 3D-Ansicht spielt Ereignisse ab | bleibt, wie es ist | neue Modellierungsoberfläche (Stufen, Eignungstabelle) |
| Backend: Speichern und CRUD | `ProductionSystemData` als Schema, eine Spalte je Sammlung, rund 15 Router, MCP-Werkzeuge | bleibt, wie es ist | Persistenz, Router und Werkzeuge neu |
| Backend: Simulationslauf | `Runner`, `df_raw`, Fortschritt über `env.pbar` | eine Stelle tauschen: übersetzen, laufen, Tabelle. Fortschrittsanzeige neu anbinden | – |
| Auswertung | Ereignistabelle | bleibt. Drei kleine Stellen: eine private WIP-Methode des v1-PostProcessors, Zeitmodell-Fabrik, Muster der Produkt-ID | direkt auf Intervallen rechnen, einfacher |
| Planer | liest das v1-Modell, schreibt `schedule`-Ereignisse, Robustheitslauf über `Runner` | bleibt. v2 fährt den Plan als Regel nach (`plan`, `replay`) | Tabellen direkt lesen |
| Materialfluss-Router, Optimierung | Interna des v1-Simulators, `prodsys.optimization`, `hash()` | laufen weiter auf v1 oder werden angepasst | Eignung steht in der Tabelle, der Abgleich entfällt |

**Pflicht ist also wenig:** die eine Stelle im Backend, die den Lauf startet, und die Fortschrittsanzeige. v1 kann als Modell- und Ergebnisformat bleiben. Was die Ereignistabelle aus v2 nicht enthält: Lade- und Entladezustände, Leerlauf- und Wartezustände der Ressourcen, Puffer- und Portnamen als Orte (v2 nennt die Ressource). Die 3D-Ansicht muss damit geprüft werden.

**Grenze der Brücke.** Sie kann nur, was v1 ausdrücken kann. Stufenweises Modellieren, Eignungstabelle, Vorranggraph, Touren und der Prüfer mit Pfad und Hinweis kommen erst mit einer eigenen Oberfläche beim Nutzer an. Das ist eine Produktentscheidung, kein technischer Zwang.

### Was weiter offen ist

| Thema | Stand |
|---|---|
| Reife | Paket mit rund 4 100 Zeilen und 108 Tests. Nichts committet |
| Übersetzer | Tray-Regeln, Zellen, Lade- und Entladeprozesse fehlen. `plan` und `replay` sind an einem aus v2 erzeugten Schedule getestet, nicht an einem Plan des Planers |
| Kundenmodelle | übersetzt und geprüft. Vergleich nur für die Sensormontage möglich, Abweichung erklärt, aber nicht behoben |
| Vergleich | zwei Modelle mit ungeklärter Abweichung (AGV-Laden, Link-Transport mit Fähigkeiten) |
| Ereignistabelle nach v1 | ohne Laden, Entladen, Leerlauf; Orte sind Ressourcen statt Puffer. Nicht mit dem Analytics-Paket und der 3D-Ansicht getestet |
| Prüfer | keine Verklemmungs-Prüfung |
| Getaktete Linie | fester Takt. Fließband, an dem Werker abdriften, fehlt |
| Teilausfall | trifft nur Einheiten, die frei sind oder gerade arbeiten |
| Touren | Regeln, keine Optimierung. Fahrplan und Zeitfenster sind da |
| Batch | nur das erste Token bringt Material und hält Ressourcen |
| Helferwahl | die Regel wird nur gefragt, wenn mehr als ein Helfer frei ist |
| Bestand | ein Materialname ist ein Bestand; getrennte Lagerorte brauchen getrennte Namen |
| Zufall | ein Zufallsstrom für alles |
| Mining | nur an simulierten Logs gezeigt |

---

## 9. Stand nach der dritten Runde (06.12.2026)

Drei Fragen standen an: Laufen alle v1-Szenarien? Fügen sich Erweiterungen ein, ohne dass v2 in ein paar Jahren wie v1 aussieht? Passt es für KI-Agenten? Dazu kamen die Nähte nach außen (M) und die ersten Punkte aus N.

### Alle v1-Szenarien

`tools/survey_v1.py` nimmt alle 48 Beispiele aus `examples/` (Skripte und Modelldateien), übersetzt sie, prüft sie und lässt beide Kerne über 2 000 Minuten mit je drei Zufallsstarts laufen.

| Urteil | Anzahl | Bedeutung |
|---|---|---|
| gleich | 28 | Ausstoß im Mittel innerhalb der Streuung; 20 davon innerhalb von 5 %, größte Abweichung 13 % |
| weicht ab | 2 | Link-Förderer, der nicht fährt (v1 kennt dort keine Leerfahrt und misst jeden Abschnitt vom Förderer aus; der Übersetzer schreibt einen Hinweis). Ein Fahrzeug, das in beiden Kernen zu 100 % belegt ist: gleiche Fahrzeit je Abschnitt, die Reihenfolge der wartenden Transporte entscheidet den Ausstoß |
| instabil | 1 | überlastetes Modell, das in beiden Kernen staut; die Starts streuen stärker als die Kerne voneinander abweichen |
| nur v2 | 7 | v1 bricht ab oder liefert nichts (zwei Link-Förderer, Ports, zwei Zellen mit Roboter, zwei Tutorial-Konfigurationen) |
| ungültig | 1 | ein Prozess ohne Ressource; beide Kerne lehnen ab |
| kein Modell | 9 | vier Optimierungs-Szenarien ohne Ressourcen, eine Datei im alten Schema, zwei Skripte, die v1 selbst ablehnt, zwei Skripte, die nie simulieren |

Von den 39 Beispielen mit einem ladbaren v1-Modell übersetzen alle, 38 bestehen den Prüfer, und alle 38 laufen. v2 ist dabei im Median 6-mal schneller (zwischen 1,5- und 11-mal). Die Tabelle in Abschnitt 8 (18 Modelle) ist damit abgelöst: AGV-Laden und Link-Transport mit Fähigkeiten stehen jetzt bei „gleich“. Ursache beim Link-Transport war, dass v2-Fahrzeuge ihr Wegenetz verließen und geradeaus fuhren.

Sinnvoll migrierbar heißt: gleiche Zeiten, gleiche Fähigkeiten, gleicher Fluss. Nicht übernommen werden weiter die Tray-Regeln, Zellen als eigene Einheit und Lade- und Entladezustände.

### Erweiterungen

Eine Erweiterung ist eine Datei mit einem Manifest und einer Auswahl aus einer geschlossenen Liste von acht Haken.

| Teil des Manifests | Wozu |
|---|---|
| `name`, `about` | Katalog |
| `columns`, `settings` | was sie einschaltet: eine Spalte oder ein Eintrag in `Model.ext` |
| `activities` | welche Wörter sie ins Log schreibt |
| `rules` | ihre Entscheidungen als Regelfamilien mit Parametern |
| `check(c)` | ihre Prüfungen; der allgemeine Prüfer kennt keine Erweiterung |
| `why(d, opt, primary)` | ihr Wartegrund für `explain` |
| `touches(c)` | worauf sie wirkt, für die Matrix der Kombinationen |

| Haken | Art | Wer nutzt ihn |
|---|---|---|
| `may_start`, `late_slot`, `started`, `phase_done`, `move_done` | Ablauf | Takt, Band, Tour, Batch, gebundene Fahrzeuge, Verriegelung |
| `duration`, `path` | Anbieter | Robotersimulation, Wegfinder, Flottensteuerung, Wegenetz |
| `happened` | Abgriff | SPS, Live-Ansicht |

Fünf Erweiterungen liegen bei: Takt (132 Zeilen), Band (136), Batch (108), Tour (273), Wege (223). Ein Modell ohne Erweiterung zahlt nichts: Haken und Abgriff werden nur eingehängt, wenn eine Spalte oder Einstellung sie verlangt.

**Wege und Verkehr.** `ext = {"paths": {"edges": [...], "capacity": 1, "stretches": {...}, "reaction": "leg", "movers": [...]}}`. Der Kern fährt die Abschnitte nacheinander und schreibt je Abschnitt eine Zeile. Ein Gang mit Kapazität ist ein Pool; ein einspuriges Stück aus mehreren Gängen ist ein Pool für alle. Ein Fahrzeug wartet an der Kreuzung und hält währenddessen nichts, deshalb verklemmt sich nichts dauerhaft. Verkehr ist damit keine neue Mechanik.

### Was verhindert, dass v2 wie v1 wird

`tests/test_architecture.py` schlägt fehl, wenn

- der Kern eine Erweiterung oder eine ihrer Spalten beim Namen nennt (geprüft für jede Kerndatei),
- der Kern über sein Zeilenbudget wächst (698 von 720) oder die Regel über 100 Zeilen,
- ein neuer Haken dazukommt oder `Policy` eine Methode je Erweiterung bekommt,
- eine Erweiterung ihre Spalten, Log-Wörter und Regeln nicht angibt,
- zwei Erweiterungen auf denselben Pool oder dieselbe Zeile wirken, ohne dass ein Test die Kombination nennt,
- eine Spalte ohne Satz und ohne Rolle dazukommt.

Ein neuer Anwendungsfall ist damit entweder eine Zeile, eine Regel oder eine Datei. Ein Griff in den Kern fällt im Test auf und muss begründet werden.

### Bausteine für Agenten

| Baustein | Inhalt |
|---|---|
| `catalog()` | jede Spalte mit einem Satz, Besitzer und Rolle; jede Regel mit Parametern; jede Erweiterung mit Spalten, Einstellungen, Haken. Aus dem Quelltext erzeugt |
| `schema()` | JSON Schema der Modelldatei, mit `x-role` je Spalte. Liegt in `schema/`, ein Test schlägt fehl, wenn es veraltet ist |
| Rollen | Tatsache, Entscheidung oder Annahme je Spalte. Die 22 Entscheidungsspalten sind der Raum, in dem ein Planer oder Agent ändern darf |
| Regeln als Daten | ein Wort oder ein Wort mit Parametern: `{"rule": "weighted", "due": 1, "setup": 5}`, `{"rule": "min_load", "min": 20, "patience": 30}`. Falscher Name oder Parameter: der Prüfer nennt die, die es gibt |
| benannte Felder | `"batch": {"min": 2, "max": 4, "patience": 15}` statt `[2, 4, "", 15]` |
| `scenario.apply`, `diff` | eine Variante ist eine Liste von Änderungen mit Pfad; `diff` gibt dieselbe Liste zurück |
| `explain.bottleneck`, `waiting` | was den Ausstoß begrenzt und warum etwas wartet, in Sätzen |
| `validate.code_in` | sagt, ob ein Modell Code enthält und damit nicht übertragbar ist |
| `audit` | was in keinem Log stehen darf; läuft in jedem Test mit |

### Zustand

| Funktion | Was sie tut | Genauigkeit |
|---|---|---|
| `fork(sim)` | unabhängige Kopie eines laufenden Laufs | exakt, samt Erweiterungen und Zufallsstrom: Kopie und Original liefern dasselbe Log |
| `snapshot(sim)` | Zustand als Daten, als JSON speicherbar | – |
| `state_at(model, log, t)` | derselbe Zustand aus einem Log, auch aus einem Ist-Log mit offenen Intervallen | wie das Log: Restzeit einer offenen Arbeit ist Erwartungswert minus Vergangenes |
| `start(model, state)` | neue Simulation, die in diesem Zustand beginnt | exakt für Arbeit, Transporte, Rüsten, Störungen, Schichten, Pufferplätze, Bestand; der Rest steht in `sim.approximations` |

`fork` ist der Weg für Was-wäre-wenn in der Steuerung: von „jetzt“ aus mehrere Regeln rechnen, ohne die Vorgeschichte zu wiederholen. `start` ist der Weg vom Shopfloor: Rückmeldungen im Log-Format, Zustand ablesen, Simulation starten.

### Challenge

„Fahrzeuge blockieren sich im Gang“ steht jetzt auf „geht“. Unverändert offen: Unterbrechung durch Eilauftrag, höchste Liegezeit, Ofenlauf nach längstem Rezept, lange Schlange vor stehender Maschine (N13). Dauer je Werker und Ofenlauf nach Inhalt sind über den Haken `duration` machbar, aber noch keine Spalte.

### Was offen ist

| Thema | Stand |
|---|---|
| Reife | rund 6 000 Zeilen Bibliothek, 180 Tests in 2,5 s. Nichts committet |
| N13 Rechenzeit lange Schlange | offen; 3 000 wartende Tokens brauchen weiter 2 s |
| N4 Liste der Entscheidungen | Freigabe, Losgröße, Unterbrechung, Wartung, Schicht fehlen |
| N5 Ziel als Daten | offen |
| N6, N7 Planungssicht, zweiter Abnehmer | offen; `touches` und `rules` der Erweiterungen sind der Anfang für „Wirkung als Daten“ |
| N8 echte Zeit | offen |
| N9 Modelltreue | offen; `state_at` und `audit_log` lesen schon ein Ist-Log |
| N14 bis N16, N18, N20, N21 | offen |
| N17 | Mengenerhaltung fehlt |
| Zustand | `start` beginnt neu statt fortzusetzen bei Tour, Taktlinie, Band, Batch, Transferlos, Fahrt über Gänge, Graph-Token. `state_at` kennt keine Tokens, die im Werk entstehen, und bei mehreren Zweigen nach „nok“ nicht den gewählten. Kein Prüfer für einen Zustand (M14) |
| Verkehr | nicht mit Touren; keine Ausweichwege, ein Fahrzeug wartet vor dem belegten Gang |
| Übersetzer | Link-Förderer, der nicht fährt, wird nicht getreu übersetzt. Tray-Regeln, Zellen, Lade- und Entladeprozesse fehlen weiter |
| Nähte | Wegfinder, Robotersimulation, Flottensteuerung, SPS sind nur gegen Attrappen getestet |
| Rundgang | `viz/` zeigt den Stand der zweiten Runde und die Ergebnisse dieser Runde in Kurzform |

---

## 10. Stand nach der vierten Runde (06.12.2026)

Vier Punkte aus N: Entscheidungen (N4), Ziel (N5), Rechenzeit der langen Schlange (N13), Mengenerhaltung (N17). Dazu eine Messreihe der Laufzeit gegen v1 (N16). Der Stand ist im Zweig `claude/simulation-backend-simplify-9f26b8` committet.

### Entscheidungen als Liste (N4)

`prodsys2/decisions.py` nennt jede Entscheidung eines Werks mit ihren Regelfamilien und Spalten: Freigabe, Los, Zuordnung, Reihenfolge, Unterbrechung, Helfer, Batch, Tour, Kapazität, Wartung, Bestand. Ein Test verlangt, dass keine Regelfamilie und keine Entscheidungsspalte ohne Eintrag bleibt. `space(model)` gibt für ein Modell jede offene Wahl als Szenario-Pfad mit heutigem Wert und Auswahl; ein Planer oder Agent ändert sie mit `apply`.

| Familie | Frage | Regeln |
|---|---|---|
| `release` je Tokentyp | darf der Auftrag jetzt ins Werk? | `at_once`, `conwip`, `workload` (Arbeitsvorrat am Engpass), `before_due` (Vorlauf vor Termin) |
| `lot` je Tokentyp | in wie vielen Losen? | `whole`, `split` (Größe), `parts` (Anzahl) |
| `preempt` je Pool | darf Wartendes Laufendes unterbrechen? | `never`, `priority`; der Rest läuft später weiter |

Was nicht freigegeben ist, steht als Zeile `backlog` im Log und im Zustand. Die Challenge-Probe „Eilauftrag unterbricht“ steht damit auf „geht“.

### Ziel als Daten (N5)

`Model.goal` steht in der Modelldatei: Kosten (Verspätung je Minute und je Auftrag, Bestand, Rüsten, Ausschuss, Minuten je Aktivität, Pool je Minute), Zielwerte (Termintreue, Ausbringung, Durchlaufzeit) und Horizont. `kpis`, `evaluate` und `rank` rechnen aus jedem Log im gleichen Format, also für Lauf, Plan und Ist gleich. Mit `fork` werden von „jetzt“ aus mehrere Regeln gerechnet und nach Kosten geordnet.

### Lange Schlange (N13)

Vorher bot jede Ankunft der Maschine die ganze Schlange neu an, und jeder Start ließ die Regel die ganze Schlange neu ordnen. Jetzt kostet eine Schlange, was in ihr geschieht, nicht ihre Länge. Wie angeboten wird, steht jetzt in `prodsys2/queues.py`; `kernel.py` behält die Regel.

| Ersparnis | Wie |
|---|---|
| Eine Ankunft wird allein angeboten | Was nicht starten kann, hat gemeldet, worauf es wartet (Pool, Material, Schicht, Erweiterung), und wird angeboten, wenn sich das ändert. Hat die ganze Schlange nicht starten können (`pool.settled`), wird nur die Ankunft gefragt |
| Die Schlange bleibt sortiert | Eine Reihenfolgeregel ist ein Wert des wartenden Auftrags (`Policy.key`): Priorität, Termin, kürzeste Arbeit, „braucht kein Rüsten“, gewichtete Summe. Ein Start sieht auf den Kopf der Schlange. Neu sortiert wird, wenn die Regel wechselt (Was-wäre-wenn), der Pool seinen Rüstzustand wechselt oder nach `sim.resort()` |
| Ein Durchgang fragt nicht mehr als nötig | Aufträge mit derselben Option bilden eine Spur. Fehlt einem ein Pool, der jedem Token dieser Option fehlen würde, wird der Rest der Spur übersprungen |

| 10 000 Tokens | vorher | jetzt |
|---|---|---|
| stauen sich vor einer Maschine ohne Werkzeug | 3 000: 2,25 s | 0,04 s (3 000: 0,01 s) |
| laufen danach ab, Regel `priority` / `edd` / `weighted` | 1,0 s / 1,8 s / 9,1 s | 0,09 s / 0,09 s / 0,11 s |
| zwei Maschinen, ein Werker | 28 s | 0,14 s |
| drei Maschinen, zwei Arbeiten, zwei Werker, `edd` | 11 s (schon mit den ersten beiden Ersparnissen) | 0,2 s |

Mit 30 000 Tokens bleiben alle Fälle unter einer Sekunde.

Das sind Ersparnisse, keine Entscheidungen. `Sim.shortcuts = False` fragt in jedem Durchgang jeden Wartenden, und das Log ist dasselbe, Zeile für Zeile. Geprüft ist das dreifach: alle Simulationen der Tests gegen den Stand vor der Änderung, alle Beispiele mit und ohne Abkürzungen (Test), und Werke aus dem Zufallsgenerator mit und ohne Abkürzungen (150 als Test, 12 000 einmalig: 4,6 Mio. Log-Zeilen, kein Unterschied, kein Befund der Prüfung, 17 statt 39 Mio. Startversuche): Maschinengruppen an zwei Orten, geteilte Werker und Werkzeuge, die ausfallen, Rüsten, Material, Transport mit Pufferplatz, Eilaufträge, Freigaberegel, jede Reihenfolgeregel.

Was weiter einzeln gefragt wird: Aufträge, die mehr sind als ihre Option (spät gebunden, Transporte, Material zu holen), alle Pools eines Modells mit einer Erweiterung, die über Starts entscheidet (Batch, Tour, Taktlinie, Band, Wege), eine Policy mit eigener `sequence` und Regeln nach Fahrzeugposition (`nearest_origin`).

Zwei Dinge gehören dazu. Eine Erweiterung, die auf Ankünfte wartet (Batch, Tour), antwortet `WAIT`; dann gilt die Schlange nicht als ausprobiert. Eine Policy, deren `sequence` Aufträge zurückhält (Plan, Linie in Perlenkette), sagt `holds_back`; eine eigene `sequence` gilt ohne Angabe als zurückhaltend, und der Kern lehnt eine ab, die „ordnet nur“ sagt und Aufträge weglässt.

### Mengenerhaltung (N17)

Kein Stück geht verloren, keines kommt aus dem Nichts. Der Prüfer rechnet für jeden Token-Typ:

    Anfangsbestand + freigegeben + entstanden − verbraucht − Ausschuss = was das Werk hält

„Was das Werk hält“ sind die Stücke in Arbeit und im Lager, die in keinem anderen Token stecken. Die linke Seite kommt aus dem Log, die rechte aus dem Zustand; weichen sie ab, ist das ein Befund. `balance(log, opening)` gibt dieselbe Rechnung als Tabelle aus.

Damit das Log allein reicht, sagt jetzt jede Zeile, die Stücke bringt oder nimmt, wie viele:

| Zeile | Bedeutung | Stand |
|---|---|---|
| `release` | ein Token kommt ins Werk | gab es |
| `consume` | Material wird Teil eines Tokens | gab es |
| `scrap` | Stücke gehen in einem Arbeitsgang verloren | gab es |
| `produce` | ein Token entsteht in einem Arbeitsgang (Nebenprodukt), oder kommt aus einem Token wieder heraus (auspacken) | neu |

Was vor Beginn des Logs schon da ist, steht im Anfangsbestand (`sim.opening`): Lagerbestand des Modells (`sim.store`), die Tokens eines Zustands, von dem aus gestartet wird, und der Bestand einer Kopie, deren Log neu beginnt.

Zwei weitere Fragen stellt der Prüfer an jedes Log, auch an einen Plan oder ein Ist-Log:

- Bearbeitet eine Zeile mehr Stücke, als ihr Token nach Freigabe und Ausschuss hat?
- Wird von einem Typ mehr verbraucht oder verschrottet, als bis dahin gekommen ist? Das wird nur gefragt, wenn der Anfangsbestand bekannt ist.

An der Tür gilt dasselbe: Eine Losregel, deren Lose nicht die Stückzahl des Auftrags ergeben, wird abgelehnt.

Geprüft ist es dreifach. Die Bilanz läuft in jedem Test auf jeder gebauten Simulation mit. Die Logs aller Simulationen der Tests sind bis auf die neuen `produce`-Zeilen dieselben wie vorher (209 Tests, 451 neue Zeilen). Und der Zufallsgenerator baut dieselben Werke jetzt auch mit Mengen: Aufträge mit mehreren Stücken in Losen, Ausschuss, Transferlose, Nebenprodukte, Material nach Stück, Auspacken (60 als Test, 10 000 einmalig: 8,2 Mio. Log-Zeilen, kein Befund, und mit wie ohne Abkürzungen dasselbe Log).

Die Prüfung hat drei Fehler gefunden, alle älter als diese Runde:

| Fehler | Folge | Behoben |
|---|---|---|
| Durchläuft ein Token denselben Arbeitsgang zweimal (Nacharbeit), entstand sein Nebenprodukt zweimal unter derselben Kennung | das erste fehlte im Bestand des Werks und in jedem Zustand, der daraus gelesen wurde | das zweite heißt `<Token>.<Typ>#2` |
| Transferlose wurden in jedem Arbeitsgang neu ab `/0` gezählt; ein Los mit zwei solchen Arbeitsgängen ergab zwei Tokens mit einer Kennung | das Werk führte nur eines der beiden; im Log stand ein Token an zwei Orten | die Lose eines Tokens werden über alle Arbeitsgänge durchgezählt, auch nach einem Start aus einem Zustand |
| Wartet ein Transferlos auf einen Helfer, konnte ein alter Weckruf des vorigen Loses die Wartezeit ab dessen Beginn ins Log schreiben | doppelte, überlappende Wartezeilen; der Pool sah überbelegt aus | ein Weckruf gilt nur für das Warten, für das er gesetzt wurde |

### Was der Zufallstest gefunden hat

Der Vergleich „mit gegen ohne Abkürzungen“ findet jede Stelle, an der ein Auftrag starten könnte und niemand ihn fragt. Er hat fünf Fehler gezeigt, drei davon älter als diese Runde:

| Fehler | Herkunft | Behoben |
|---|---|---|
| Bei einem Teil-Ausfall mit gleichzeitig gestarteten Läufen hing es von der Lage im Speicher ab, welcher Lauf anhält; derselbe Lauf gab in zwei Prozessen verschiedene Logs | älter | die zuletzt gestartete Arbeit hält an; ein Test rechnet denselben Lauf in drei Prozessen |
| Ein Auftrag, der zwei Werker aus einer Gruppe braucht, nahm denselben zweimal | älter | ein Pool zählt je Gruppe einmal; passt die erste Wahl nicht, wird jede Aufteilung probiert |
| Die Helfer-Regel `least_used` zählte auch erfolglose Versuche | älter | sie zählt, was genommen wurde (`Pool.taken`) |
| Die Unterbrechung (N4) hielt laufende Arbeit an, auch wenn der Eilauftrag danach nicht starten konnte; mit einem Helfer im Spiel lief das endlos | N4, diese Runde | unterbrochen wird nur für einen Auftrag, der übernehmen kann; sonst wird gefragt, wenn der fehlende Pool zurück ist |
| Verlor eine Maschinengruppe Einheiten, galt ihre Schlange weiter als ausprobiert | N13, erster Teil | die Schlange gilt dann als nicht ausprobiert |

### Laufzeit gegen v1 nach Lauflänge (N16)

Gemessen sind die 18 Beispielmodelle von v1, die sich als Datei laden lassen, über 1 Tag, 1 Woche, 30 Tage und 1 Jahr Simulationszeit. Jeder Lauf ist ein eigener Prozess; gezählt sind Lauf und Kennzahlen, nicht der Import. v1 rechnet mit seinem Runner und PostProcessor, v2 das übersetzte Modell aus der Modelldatei.

| Simulationszeit | Modelle im Vergleich | v2 schneller, Median | Spanne |
|---|---|---|---|
| 1 Tag | 17 | 7,6× | 2,6× bis 61× |
| 1 Woche | 17 | 11,5× | 0,7× bis 484× |
| 30 Tage | 8 | 14× | 5,5× bis 38× |

Der Abstand wächst mit der Lauflänge, weil die Auswertung in v1 schneller wächst als der Lauf: Bei einer Woche sind es 40 bis 60 % der Zeit, bei 30 Tagen bis zu 80 %. In v2 sind es 11 bis 15 %. Für eine Woche braucht v1 0,5 bis 1,3 GB Speicher, v2 44 bis 84 MB; v1 erzeugt je fertigem Teil 120 bis 280 Ereignisse, v2 7 bis 18. Ein Jahr rechnet v2 je nach Modell in 4 bis 70 s; v1 ist dort nicht gemessen, weil schon 30 Tage 2 bis 4 GB brauchen. Das Log im Speicher ist dann auch in v2 die Grenze: 3 bis 4 Mio. Zeilen sind 1,3 bis 2,8 GB (N15).

v2 rechnet 90 000 bis 140 000 Ereignisse je Sekunde, und die Laufzeit wächst mit der Lauflänge linear. Drei Fälle tun das nicht:

| Fall | Messung | Ursache |
|---|---|---|
| zwei Wegenetze mit je eigenen Fahrzeugen, Transporte stauen sich | 1 Woche 9,1 s (v1 6,5 s), 30 Tage 154 s | ein Transport wartet auch bei den Fahrzeugen des anderen Netzes; jedes freie Fahrzeug fragt alle durch, die es nie fahren kann |
| Montage, Aufträge warten auf Teile | 30 Tage 1,2 s, 1 Jahr 116 s | wer auf Material wartet, wird bei jedem Durchgang einzeln gefragt |
| viele Fahrzeuge | 1 000 Maschinen: ohne Transport 57 000 Ereignisse je Sekunde, mit 20 Fahrzeugen 40 000, mit 200 Fahrzeugen 14 000 | ein Transport stellt sich bei jedem Fahrzeug an, das ihn fahren könnte |

Alle drei gehören zu dem, was nach N13 noch einzeln gefragt wird. Zwei Fehler hat die Messung gezeigt, beide sind behoben: Eine Schlange wurde bei jedem Rüstwechsel neu sortiert, auch wenn ihre Regel den Rüstzustand nicht ansieht (eine Woche 2,7 s statt 0,7 s), und eine Modelldatei ließ sich nicht wieder lesen, wenn eine Zeile ein Teil verbraucht oder ein Nebenprodukt ohne eigene Route erzeugt.

Für Studien zählt die Zahl der Läufe: In 12 Prozessen rechnet v2 rund 8-mal so viele Läufe wie in einem (126 je Sekunde für das Beispielmodell über eine Woche). Eine Alternative von einem eingeschwungenen Zustand aus kostet 26 ms für die Kopie und 8 ms für einen Tag statt 255 ms für den Neustart mit 30 Tagen Vorlauf.

### Optimierung, Studie und Sensitivität (Entwurf, nicht entschieden)

**Was v1 hat.** NSGA-II, Simulated Annealing, Tabu-Suche und ein MILP für die Kapazität. Eine Lösung ist eine Kopie des v1-Datenmodells; die Operatoren (Maschine, Prozessmodul, Transportmittel hinzufügen, entfernen, verschieben; Steuerungs- und Routingregel wechseln) arbeiten nur auf diesem Datenmodell und reparieren es nach jedem Zug. Die Simulation hängt nur über die Bewertung daran: ein voller Lauf je Lösung und Seed, vier Kennzahlen als gewichtete Summe. Werker, Schichten, WIP-Grenze, Puffer und Losgrößen kann v1 nicht bewegen; eine Sensitivitäts- oder Engpassanalyse gibt es nicht.

**Zwei Wege nach v2.**

| Weg | Was bleibt, was sich ändert | Grenze |
|---|---|---|
| A, Brücke | Optimierer und Operatoren von v1 bleiben; nur die Bewertung rechnet über den Übersetzer mit v2. Jede Bewertung wird rund 7- bis 14-mal schneller | es bleibt bei dem, was v1 ausdrückt, und bei dem, was der Übersetzer abdeckt |
| B, neu in v2 (Vorschlag) | Eine Lösung ist eine Liste von Änderungen an einem Basismodell (`scenario.apply`). Züge kommen aus `space(model)`, die Bewertung aus `evaluate(model, log, goal)`. Die Suchverfahren selbst sind unabhängig vom Modell und bleiben nutzbar | die Operatoren von v1 entfallen: „Maschine duplizieren“ ist `pools[x].capacity + 1` |

**Studie als Daten.** Basismodell, Ziel, Hebel (welche Entscheidungen sich bewegen dürfen, mit Grenzen und einmaligen Kosten), Verfahren (alle Kombinationen, ein Hebel nach dem anderen, Suche) und Budget an Läufen. Was optimiert werden soll, ist dann ein Filter auf die Hebel:

| Frage | Hebel |
|---|---|
| ganze Halle | alle |
| einzelne Engpässe duplizieren | Kapazität der Pools, die `bottleneck` und `limits` zuoberst nennen |
| Schichtmodell | Kalender: Fenster und Einheiten |
| Zahl der Werker | Kapazität des Werker-Pools |
| Rüsten | Reihenfolgeregel und Rüstzeiten |

Die Rollen aus N3 trennen die beiden Fragen: Entscheidungen gehören in die Optimierung, Annahmen und Tatsachen (Prozesszeit, Rüstzeit, Reparaturdauer, Ausschuss) in die Sensitivität: Wo lohnt sich eine Verbesserung?

**Sensitivität als Skizze** (`tools/sensitivity.py`, nicht Teil der Bibliothek): ein Hebel nach dem anderen, gleiche Seeds wie die Basis, Differenz je Seed. Am Werk der Modelltests, 10 Tage, 8 Seeds, 15 Hebel, 128 Läufe in 17 s:

| Änderung | Ausstoß | Durchlaufzeit |
|---|---|---|
| Schicht des Werkers 60 min länger | +12,1 % (±1,6) | −18,1 % |
| Sägezeit −10 % | +8,8 % (±1,3) | |
| ein Werker mehr | +5,3 % | |
| Reparaturdauer der Säge halbiert | +2,3 % | |
| Fräszeit −10 % | 0,0 % (±1,3) | |
| eine Säge mehr | 0,0 % | |

Zwei Vorbehalte. Ein Hebel nach dem anderen sieht nicht, wohin der Engpass wandert: den besten Hebel setzen und neu rechnen. Und die Streuung bleibt bei 1 bis 3 %, obwohl die Seeds gepaart sind, weil ein Zufallsstrom alle Ziehungen bedient und eine Änderung jede spätere Ziehung verschiebt; ein Strom je Quelle macht kleine Wirkungen sichtbar (N14).

**Was dafür fehlt:** Grenzen und Kosten je Hebel, ein Läufer für Studien (Wiederholungen, mehrere Prozesse, Vorlauf, Start aus einem Zustand: N14 und N2), ein Zufallsstrom je Quelle, die Studie als Datei.

**Messung wiederholen:** `python -m tools.bench_v1 export`, dann `all` und `report`; die Zeilen dieser Messung stehen in `tools/bench_v1.jsonl`. `one v2` braucht nur die Standardbibliothek und läuft so auch auf einem anderen Interpreter.

### Was offen ist

| Thema | Stand |
|---|---|
| Studie und Optimierung | Entwurf oben, nichts davon ist gebaut außer der Skizze `tools/sensitivity.py` |
| Reife | rund 6 850 Zeilen Bibliothek, 242 Tests in 10 s. `kernel.py` hat 710 von 720 Zeilen |
| N13 | Abkürzungen greifen nicht bei spät gebundenen Aufträgen, Transporten, Material, in Modellen mit Erweiterungen und bei Regeln nach Fahrzeugposition |
| N4 | Überstunden als Regel, Lose zusammenführen, Wahl des Fahrzeugs als Daten |
| N16 | Die drei Fälle oben als Test mit Schranke; Ereignisse je Sekunde und großes Modell als Test. Python 3.14 mit JIT und PyPy sind nicht gemessen |
| N6 bis N9, N14, N15, N18, N20, N21 | offen wie in Abschnitt 9 |
| N17 | Material eines Tokens, das ganz Ausschuss wird, erscheint nicht als verloren. `state_at` liest die neuen `produce`-Zeilen noch nicht: Tokens, die im Werk entstehen, fehlen in einem Zustand aus dem Log weiter. Keine Bilanz je Auftrag |

---

## Anhang: Dateien

| Ort | Inhalt |
|---|---|
| `README.md` | Aufbau, Start, Beispiel, wie man erweitert |
| `prodsys2/` | die Bibliothek, siehe Abschnitt 8 |
| `examples/scenarios.py` | Szenarien A–G und R |
| `examples/scenarios2.py` | Szenarien T, Q, B, V, L, M, X: die Punkte aus dem Review |
| `examples/stages.py` | Stufenmodell S0–S4, `diagnose`, `profile` |
| `examples/challenge.py` | Fälle, die noch nicht gehen, als Proben |
| `tools/compare_v1.py` | Vergleich v1 gegen v2, schreibt `compare_v1.json` |
| `tools/survey_v1.py` | alle v1-Beispiele gegen v2, schreibt `survey_v1.json` |
| `tools/bench_v1.py` | Laufzeit v1 gegen v2 nach Lauflänge, schreibt `bench_v1.jsonl`; dazu Profil und Läufe je Sekunde in mehreren Prozessen |
| `tools/sensitivity.py` | Skizze: ein Hebel nach dem anderen, Wirkung auf Ausstoß und Durchlaufzeit |
| `schema/` | `model.schema.json`, `catalog.json`: erzeugt mit `python -m prodsys2.catalog` |
| `tools/export_viz.py` | Daten für den Rundgang |
| `tests/` | 180 Tests, Ergebnisse der Szenarien als Referenz in `tests/golden/` |
| `viz/` | Rundgang |
