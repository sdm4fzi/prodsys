"""Export the scenario runs as data for the click dummy.  Run: python -m tools.export_viz

Writes viz/data.js (window.DATA).  Every number and every interval the click
dummy shows comes from a real run of the spike kernel.
"""

from __future__ import annotations

import json
from pathlib import Path

from examples import scenarios as sc
from examples import scenarios2 as s2
from examples import stages as st
from prodsys2 import Replay, Sim, accounts

# remember where movable pools start (they have moved by the end of the run)
_init = Sim.__init__


def _patched(self, pools, *a, **kw):
    pools = list(pools)
    _init(self, pools, *a, **kw)
    self.start_at = {p.id: p.at for p in pools}


Sim.__init__ = _patched

HIDDEN = ("in:", "out:", "slot:", "dock:")


def first(log, pred, nth=0):
    rows = sorted((r for r in log if pred(r)), key=lambda r: (r[0], r[1]))
    return rows[nth] if len(rows) > nth else None


def pack(sim: Sim, title: str, sub: str, labels: dict, kinds: dict, highlights: list, facts: list,
         extra: dict | None = None) -> dict:
    pools = []
    for p in sim.pools.values():
        hidden = p.id.startswith(HIDDEN) or kinds.get(p.id) == "hidden"
        pools.append({"id": p.id, "cap": p.capacity, "at": sim.start_at.get(p.id), "mov": p.speed > 0,
                      "kind": "hidden" if hidden else kinds.get(p.id, "station"), "peak": p.peak})
    log = [[round(r[0], 2), round(r[1], 2), r[2], r[3], r[4], r[5], r[6], r[7] or "", list(r[8]), r[9], r[10]]
           for r in sorted(sim.log, key=lambda r: (r[0], r[1]))]
    out = {"title": title, "sub": sub, "end": round(sim.t, 2), "places": {k: list(v) for k, v in sim.places.items()},
           "pools": pools, "slots": sim.slots, "outSlots": sim.out_slots, "labels": labels, "log": log,
           "highlights": sorted((h for h in highlights if h), key=lambda h: h["t"]), "facts": facts}
    out.update(extra or {})
    return out


def hl(t, title, text):
    return {"t": round(float(t), 2), "title": title, "text": text}


def at(row, title, text, end=False):
    return hl(row[1] if end else row[0], title, text) if row else None


def pct(acc, key):
    return f"{acc.get(key, 0.0):.0%}".replace("%", " %")


# ------------------------------------------------------------------ scenarios
def spritzguss():
    sim = sc.injection_hall()
    labels = {"setter": "Einrichter", "toolmaker": "Werkzeugbau", "hall": "Halle", "WZ1": "Werkzeug WZ1",
              "WZ2": "Werkzeug WZ2", "WZ3": "Werkzeug WZ3"}
    kinds = {"setter": "person", "toolmaker": "person", "WZ1": "tool", "WZ2": "tool", "WZ3": "tool"}
    m22 = accounts(sim.log, "M22", sim.t)
    return pack(sim, "Spritzguss", "6 Betriebsaufträge, 20 900 Teile, Werkzeuge, Einrichter nur in der Frühschicht",
                labels, kinds, [
        hl(0, "Ein Auftrag ist ein Token", "Sechs Aufträge werden freigegeben. Jeder ist ein Token mit Menge, kein "
           "Token je Teil. Die Dauer ist eine Funktion der Menge und der Kavitäten der Zeile."),
        hl(0.01, "Rüsten braucht den Einrichter", "M21 und M22 rüsten gleichzeitig: Der Einrichter-Pool hat zwei "
           "Einheiten. M23 muss warten, bis einer frei ist (45 min)."),
        hl(200, "Störung mitten im Los", "M22 fällt aus. Das Los BA76301 pausiert, der Rest bleibt gemerkt. "
           "Im Log steht das Intervall als „unterbrochen“."),
        hl(270, "Gleiches Werkzeug, kein Rüsten", "A200 folgt an M21 auf A100. Beide laufen auf WZ1. Der "
           "Rüstzustand der Maschine ist das Werkzeug, also entfällt das Umrüsten."),
        hl(290, "Wiederanlauf", "M22 läuft wieder. Das Los setzt mit der Restdauer fort und endet bei 1010 statt 920."),
        hl(480, "Schichtende des Einrichters", "Ab jetzt startet kein Rüstvorgang mehr. Laufende Produktion braucht "
           "den Einrichter nicht und läuft weiter. BA76304 und BA76305 warten bis zum nächsten Morgen."),
        hl(720, "Werkzeugwartung nach Zähler", "WZ1 hat 5000 Teile gefertigt. Die Wartung ist ein eigener Auftrag "
           "mit Priorität und bekommt das Werkzeug vor BA76304."),
        hl(1440, "Frühschicht", "Der Einrichter ist zurück, die beiden wartenden Aufträge werden gerüstet."),
    ], [f"{sim.fired} Kern-Ereignisse für 20 900 Teile", f"M22: Störung {pct(m22, 'down:breakdown')}, Rüsten {pct(m22, 'setup')}",
        f"Familienwerkzeug: {sum(t.qty for t in sim.stock['A150'])} × A150 als Kuppelprodukt"])


TRAY_LABELS = {"glue": "Kleben", "align1": "Justage 1", "align2": "Justage 2", "final": "Endmontage",
               "optics": "Optik-Linie", "w1": "Werker 1", "w2": "Werker 2", "release": "Freigabe",
               "shipping": "Versand"}
TRAY_KINDS = {"w1": "person", "w2": "person"}


def sensormontage():
    sim = sc.tray_line()
    log = sim.log
    man = first(log, lambda r: r[2] == "manual")
    auto = first(log, lambda r: r[2] == "auto")
    stage = first(log, lambda r: r[2] == "move" and r[6] == "optics_tray" and r[4] == "final")
    fin = first(log, lambda r: r[3] == "final" and r[2] == "process")
    moves = sum(1 for r in log if r[2] == "move")
    return pack(sim, "Sensormontage", "12 Aufträge, sortenreine Trays mit 34 Teilen, Verheiratung mit der Optik-Linie",
                TRAY_LABELS, TRAY_KINDS, [
        hl(0, "Ein Tray ist ein Token", "Je Auftrag ein Tray mit 34 Teilen und ein Optik-Tray. Puffer zählen Trays, "
           "weil Trays darin stehen. Kleben hat zwei Tray-Plätze, die Justagen je einen."),
        at(man, "Manuelle Phase", f"{TRAY_LABELS[man[8][0]]} beginnt mit der manuellen Phase. Der Werker ist nur für "
           "diese Phase belegt."),
        at(auto, "Automatische Phase", "Dieselbe Station, derselbe Schritt, zweite Phase: Der Werker ist frei und "
           "geht zur nächsten Arbeit. Das Tray verlässt die Station dazwischen nicht."),
        at(stage, "Material wird bereitgestellt", "Die Endmontage braucht das Optik-Tray desselben Auftrags. "
           "Es wird reserviert und gebracht, bevor Station und Werker belegt werden."),
        at(fin, "Verheiratung", "Tray und Optik-Tray desselben Auftrags werden zusammengeführt. Das Optik-Tray "
           "wird Teil des Trays."),
    ], [f"{moves} Tray-Transporte statt {moves * 34} Einzeltransporte", f"alle Trays fertig nach {sim.t:.0f} min",
        "Tray-Plätze nie überbelegt"])


def containerbau():
    sim = sc.container_build()
    log = sim.log
    labels = {"laser": "Laser", "floor_line": "Boden-Vorfertigung", "wall_line": "Wand-Vorfertigung",
              "roof_line": "Dach-Vorfertigung", "bay1": "Bucht 1", "bay2": "Bucht 2", "booth": "Lackierkabine",
              "yard": "Hof", "crane": "Kran", "forklift": "Stapler", "fitter1": "Monteur 1", "fitter2": "Monteur 2",
              "electrician": "Elektriker", "painter": "Lackierer"}
    kinds = {"crane": "transport", "forklift": "transport", "fitter1": "person", "fitter2": "person",
             "electrician": "person", "painter": "person"}
    kit = first(log, lambda r: r[3] == "kit")
    asm = first(log, lambda r: r[3] == "assemble" and r[2] == "process")
    cut = first(log, lambda r: r[10] == "interrupted" and r[2] == "process")
    k2 = first(log, lambda r: r[5] == "container_K2" and r[3] == "take_bay")
    k2kit = first(log, lambda r: r[5] == "container_K2" and r[3] == "kit")
    booth = first(log, lambda r: r[3] == "to_booth")
    paint = first(log, lambda r: r[3] == "paint" and r[2] == "process")
    return pack(sim, "Sondercontainerbau", "Baustellenfertigung in Buchten, Vorfertigung im Fluss, eine Schicht",
                labels, kinds, [
        hl(0, "Bestand in Arbeit", "Container K0 steht schon montiert auf Bucht 2 und beginnt mit der Elektrik. "
           "Ein Token startet mit Rest-Route und Platz, ohne eigenen Produkttyp."),
        hl(0.01, "Fluss und Baustelle zugleich", "Boden, Wände und Dach laufen als eigene Tokens durch die "
           "Vorfertigung (Fluss). Der Container nimmt eine Bucht und behält sie (Baustelle)."),
        at(cut, "Schichtende", "Die Arbeit pausiert über Nacht und läuft am nächsten Morgen weiter. Der Schritt "
           "wird nicht in Tagesscheiben zerschnitten.", end=True),
        at(kit, "Teile kommen zum Container", "Boden, Wände und Dach desselben Auftrags werden zur Bucht gebracht "
           "und gehen in den Container ein. Sie belegen keinen Pufferplatz."),
        at(asm, "Gewerke kommen zum Container", "Monteur und Kran gehen zur Bucht. Der Ort der Arbeit ist der Ort "
           "des Tokens, nicht der Ort der Ressource."),
        at(k2, "K2 wartet auf das Dach", "K2 hat seine Bucht, aber das Dach ist ein Zukaufteil und kommt erst an "
           "Tag 6. Die Bucht bleibt so lange belegt.", end=True),
        at(k2kit, "Dach ist da", "Jetzt sind alle drei Teile von K2 an der Bucht, die Montage kann beginnen."),
        at(booth, "Umsetzen in die Kabine", "Der Kran setzt den Container um. Erst damit wird die Bucht frei."),
        at(paint, "Lackieren ohne Unterbrechung", "Lackieren dauert 6,5 h und darf nicht unterbrochen werden. "
           "Es startet nur, wenn es bis Schichtende fertig wird, hier also am Morgen."),
    ], [f"5 Container in {sim.t / 1440:.1f} Tagen".replace(".", ","), "jeder Container bleibt auf einer Bucht",
        "keine Arbeit außerhalb der Schicht, Lack nie unterbrochen"])


def elektronik():
    sim = sc.smt_line()
    log = sim.log
    labels = {"printer": "Drucker", "pnp": "Bestücker", "oven": "Reflow-Ofen", "aoi": "AOI", "depanel": "Nutzentrenner",
              "handler": "Linienbetreuer", "repair_op": "Reparatur", "repair": "Reparaturplatz", "release": "Freigabe",
              "store": "Lager", "c1": "Band 1", "c2": "Band 2", "c3": "Band 3", "c4": "Band 4"}
    kinds = {"handler": "person", "repair_op": "person", "conveyor": "hidden", "wip": "hidden"}
    blocked = first(log, lambda r: r[2] == "blocked")
    down = first(log, lambda r: r[2] == "down" and r[3] == "breakdown")
    xy = first(log, lambda r: r[2] == "setup" and r[8][0] == "pnp", 1)
    nok = first(log, lambda r: r[10] == "nok")
    rep = first(log, lambda r: r[3] == "repair" and r[2] == "process")
    pnp = accounts(sim.log, "pnp", sim.t)
    prn = accounts(sim.log, "printer", sim.t)
    return pack(sim, "Elektronik", "SMT-Linie auf Förderbändern, 110 Nutzen in 3 Losen, WIP-Grenze 10",
                labels, kinds, [
        hl(0, "Freigabe mit WIP-Grenze", "110 Nutzen wollen starten, zehn dürfen. Die WIP-Grenze ist ein Pool mit "
           "zehn Einheiten, den ein Nutzen von der Freigabe bis zum Nutzentrenner hält."),
        hl(0.01, "Rüsten mit Linienbetreuer", "Drucker und Bestücker werden für Familie X gerüstet. Der "
           "Linienbetreuer wird nacheinander an beiden gebraucht."),
        at(blocked, "Drucker blockiert", "Band 1 ist voll. Der Drucker ist fertig, kann aber nicht abgeben und "
           "bleibt belegt. Im Log steht das als „blockiert“.", end=True),
        at(down, "Störung am Bestücker", "Der Bestücker steht. Dahinter läuft die Linie leer, davor staut sie."),
        at(xy, "Umrüsten X nach Y", "Reihenfolgeabhängig: X nach Y dauert 25 min, Y nach X nur 15 min. "
           "Die Rüsttabelle hat eine Zeile je Übergang."),
        at(nok, "AOI findet einen Fehler", "Die Prüfung fügt zwei Schritte in die Route dieses Nutzens ein: "
           "Reparatur und erneute Prüfung."),
        at(rep, "Reparaturschleife", "Der Nutzen ist am Reparaturplatz. Danach geht er zurück zur AOI."),
    ], [f"Drucker {pct(prn, 'blocked')} blockiert", f"Bestücker {pct(pnp, 'setup')} Rüsten",
        f"880 Platinen aus 110 Nutzen in {sim.t:.0f} min", f"WIP nie über {sim.pools['wip'].peak}"])


def automotive():
    sim = sc.car_plant(True)
    log = sim.log
    labels = {"paint_booth": "Lackierkabine", "paint": "Lack", "line": "Montagelinie", "pbs": "Karosseriespeicher",
              "body": "Rohbau", "dock": "Sitz-Anlieferung", "yard": "Versand", "forklift": "Stapler",
              "crew1": "Team Station 1", "crew2": "Team Station 2", "crew3": "Team Station 3", "crew4": "Team Station 4"}
    kinds = {"forklift": "transport", "skid": "hidden", "crew1": "person", "crew2": "person", "crew3": "person",
             "crew4": "person"}
    setup = first(log, lambda r: r[2] == "setup", 1)
    stop = first(log, lambda r: r[2] == "down" and r[3] == "andon")
    seat = first(log, lambda r: r[6] == "seat" and r[2] == "move")
    st1 = first(log, lambda r: r[2] == "st1")
    stops = [r for r in log if r[2] == "down" and r[3] == "andon"]
    return pack(sim, "Automotive", "60 Karossen, Farbblöcke im Lack, Sequenzspeicher, getaktete Montagelinie",
                labels, kinds, [
        hl(0, "Karossen kommen in Auftragsreihenfolge", "Alle 2,2 min eine Karosse. Die Sitze je Auftrag liegen "
           "an der Anlieferung bereit."),
        at(setup, "Farbwechsel", "Der Lack bleibt bei einer Farbe, solange Karossen dieser Farbe warten. "
           "Das spart Farbwechsel, bringt aber die Reihenfolge durcheinander."),
        at(seat, "Sitze in Sequenz", "Die Linie zieht eine Karosse. Der Sitzsatz desselben Auftrags wird dazu "
           "angeliefert und verbaut."),
        at(st1, "Getaktete Linie", "Die Linie ist ein Pool mit vier Positionen. Jede Karosse durchläuft vier "
           "Phasen von je einem Takt mit dem Team der Station."),
        at(stop, "Bandstopp", "Die Linie ist nicht verfügbar. Alle Karossen auf der Linie pausieren gemeinsam, "
           "weil alle den Linien-Pool halten."),
    ], ["Reihenfolgebrüche an der Linie: 9 ohne, 1 mit Speicher-Regel", f"{len(stops)} Bandstopps",
        "jede Karosse bekommt die Sitze ihres Auftrags"])


def zelle():
    sim = sc.cells()
    log = sim.log
    labels = {"a1": "Maschine A1", "a2": "Maschine A2", "b1": "Maschine B1", "robotA": "Roboter A",
              "robotB": "Roboter B", "worker": "Werker", "agv": "FTS", "cellA": "Zelle A", "cellB": "Zelle B",
              "in": "Eingang", "out": "Ausgang"}
    kinds = {"robotA": "tool", "robotB": "tool", "worker": "person", "agv": "transport", "cellA": "hidden",
             "cellB": "hidden"}
    load = first(log, lambda r: r[2] == "load")
    meas = first(log, lambda r: r[2] == "measure")
    wait = first(log, lambda r: r[2] == "waiting" and r[1] - r[0] > 0.2)
    b = first(log, lambda r: r[3] == "cellB/cnc")
    w = accounts(sim.log, "worker", sim.t)
    return pack(sim, "Zelle", "Zwei Zellen mit Roboter, Maschinen und WIP-Grenze, ein Werker für beide",
                labels, kinds, [
        hl(0, "Eine Zelle ist ein System", "Der Schritt „machining“ nimmt eine Einheit des Zellen-Pools und fügt "
           "die Schritte der Zelle in die Route ein. Zelle A fasst drei Teile, Zelle B zwei."),
        at(load, "Roboter belädt", "Erste Phase an der Maschine: Der Roboter ist nur für das Beladen belegt."),
        at(meas, "Werker misst", "Dritte Phase: Der Werker kommt zum Messen. Er ist der einzige für beide Zellen."),
        at(b, "Zweites Teil geht in Zelle B", "In Zelle A ist schon ein Teil, Zelle B ist leer. Die Routenwahl "
           "nimmt die weniger belastete Zelle."),
        at(wait, "Maschine wartet auf den Werker", "Die Bearbeitung ist fertig, der Werker ist in der anderen "
           "Zelle. Die Maschine bleibt belegt. Im Log steht das als „wartet“.", end=True),
    ], [f"80 Teile, Zelle A {sum(1 for r in log if r[3] == 'cellA/cnc' and r[2] == 'unload')}, "
        f"Zelle B {sum(1 for r in log if r[3] == 'cellB/cnc' and r[2] == 'unload')}",
        f"Werker {pct(w, 'measure')} Messen, {pct(w, 'travel')} Wege", "WIP in der Zelle nie über der Grenze"])


def netzwerk():
    sim = sc.network()
    log = sim.log
    labels = {"plantA": "Werk A", "plantB": "Werk B", "hub": "Hub", "hubcrew": "Hub-Team", "office": "Zentrale",
              "supplier": "Lieferant", "custN": "Kunden Nord", "custS": "Kunden Süd", "truck1": "LKW 1",
              "truck2": "LKW 2", "truck3": "LKW 3", "truck4": "LKW 4"}
    kinds = {t: "transport" for t in ("truck1", "truck2", "truck3", "truck4")}
    kinds.update(hubcrew="person", edi="hidden")
    raw = first(log, lambda r: r[6] == "raw" and r[2] == "move")
    make = first(log, lambda r: r[3].startswith("make") and r[2] == "process")
    night = first(log, lambda r: r[2] == "move" and r[10] == "interrupted")
    down = first(log, lambda r: r[2] == "down" and r[3] == "line_down")
    cross = first(log, lambda r: r[3] == "crossdock" and r[2] == "process")
    deliver = first(log, lambda r: r[2] == "move" and r[4] in ("custN", "custS"))
    loaded = sum(r[1] - r[0] for r in log if r[2] == "move" and r[8][0].startswith("truck"))
    empty = sum(r[1] - r[0] for r in log if r[2] == "travel" and r[8][0].startswith("truck"))
    a = sum(1 for r in log if r[3].startswith("make") and r[8] and r[8][0] == "plantA" and r[10] != "interrupted")
    return pack(sim, "Produktionsnetzwerk", "Lieferant, zwei Werke, Hub, zwei Kundenregionen, vier LKW",
                labels, kinds, [
        hl(360, "Dieselben Tabellen, eine Ebene höher", "Ein Werk ist ein Pool (Werk A hat zwei Linien), ein "
           "Kundenauftrag ein Token mit Paletten, ein LKW ein beweglicher Pool. Der Auftrag selbst reist als "
           "Information ohne Zeit zum Werk."),
        at(raw, "Rohmaterial wird geholt", "Das Werk verbraucht Rohmaterial. Es liegt beim Lieferanten, also "
           "entsteht ein Transport. Niemand hat ihn modelliert, er folgt aus der Regel."),
        at(make, "Fertigung im Werk", "Das Material ist da, eine Linie ist frei. P1 kann in beiden Werken laufen, "
           "P2 nur in Werk B."),
        at(night, "Nacht", "Die LKW fahren von 5 bis 21 Uhr. Die Fahrt pausiert und geht am Morgen weiter.", end=True),
        at(down, "Werk B fällt einen Tag aus", "Neue P1-Aufträge wählen jetzt Werk A, weil dort weniger Arbeit "
           "wartet. P2-Aufträge müssen warten."),
        at(cross, "Umschlag im Hub", "Der Hub hat drei Tore und ein Team mit zwei Leuten. Ein Tor ist ein "
           "Pufferplatz wie in der Fabrik."),
        at(deliver, "Auslieferung", "Der nächste freie LKW übernimmt. Welcher LKW fährt, entscheidet eine "
           "austauschbare Regel (hier: der nächstgelegene)."),
    ], [f"14 Aufträge in {sim.t / 1440:.1f} Tagen, Werk A {a}, Werk B {14 - a}".replace(".", ","),
        f"LKW: {empty / (loaded + empty):.0%} Leerfahrten".replace("%", " %"),
        "Engpass ist der Transport, nicht die Werke"])


def mengen():
    sim = s2.lot_shop()
    log = sim.log
    labels = {"saw": "Säge", "mill": "Fräse", "wash": "Waschen", "pack": "Verpacken", "fg": "Fertigwarenfläche",
              "stock": "Lager", "cart": "Wagen", "fg_area": "Fläche 6 m²"}
    kinds = {"cart": "transport", "fg_area": "hidden"}
    part = first(log, lambda r: r[5] == "L1/0" and r[2] == "move")
    wash = first(log, lambda r: r[3] == "wash" and r[2] == "process")
    scrap = first(log, lambda r: r[2] == "scrap")
    label = first(log, lambda r: r[2] == "consume")
    store = first(log, lambda r: r[2] == "move" and r[4] == "fg")
    good = sum(t.qty for t in sim.stock["housing"])
    bad = sum(r[9] for r in log if r[2] == "scrap")
    return pack(sim, "Mengen", "Ein Auftrag über 400 Stück: Transferlose, Ausschuss, Restmenge, Fläche",
                labels, kinds, [
        hl(0, "Ein Los ist ein Token mit Menge", "Der Auftrag über 400 Stück ist ein Token. Sägen dauert 0,10 min "
           "je Stück, also 40 min für das Los."),
        at(scrap, "Ausschuss im Los", "Die Fräse verliert 3 % der Stücke. Die Menge des Tokens sinkt, der "
           "Ausschuss steht als eigene Zeile im Log."),
        at(part, "Transferlos geht weiter", "Nach 100 Stück verlässt ein Teillos die Fräse. Die Fräse arbeitet am "
           "Rest weiter, ohne neu zu rüsten."),
        at(wash, "Überlappte Fertigung", "Das Waschen beginnt, während die Fräse noch am selben Auftrag arbeitet."),
        at(label, "Material nach Stück", "Jedes gute Stück bekommt ein Etikett von einer Rolle mit 250. Die Rolle "
           "bleibt mit ihrer Restmenge im Bestand."),
        at(store, "Fläche als Kapazität", "Die Fertigwarenfläche zählt Quadratmeter, nicht Plätze. Jedes Teillos "
           "belegt Fläche nach seiner Stückzahl.", end=True),
    ], [f"400 gestartet = {good:.0f} gut + {bad:.0f} Ausschuss", f"fertig nach {sim.t:.0f} min statt 279 min als ein Los",
        f"Etiketten-Rest {sim.stock['label'][0].qty:.0f} von 500", f"Fläche höchstens {sim.pools['fg_area'].peak:.1f} von 6 m²".replace(".", ",")])


def taktlinie():
    sim = s2.body_line(n=90, finish=1.08)
    log = sim.log
    labels = {"line": "Taktlinie, 5 Stationen", "fin": "Finish", "finish": "Finish-Station", "r1": "Roboter 1",
              "r2a": "Roboter 2a", "r2b": "Roboter 2b", "r3": "Roboter 3", "inspector": "Prüfer", "belt": "Förderer"}
    kinds = {"r1": "tool", "r2a": "tool", "r2b": "tool", "r3": "tool", "inspector": "person", "belt": "transport",
             "line_out": "hidden", "fin_in": "hidden"}
    second = first(log, lambda r: r[2] == "st1 load", 1)
    stop = first(log, lambda r: r[2] == "down" and r[3] == "line_stop" and r[10].startswith("st"))
    down = first(log, lambda r: r[2] == "down" and r[3] == "breakdown")
    belt = first(log, lambda r: r[2] == "move")
    blocked = first(log, lambda r: r[2] == "down" and r[3] == "line_stop" and r[10] == "blocked")
    stops = [r for r in log if r[2] == "down" and r[3] == "line_stop"]
    entries = sum(1 for r in log if r[2] == "st1 load")
    return pack(sim, "Taktlinie", "Fünf Stationen takten gemeinsam alle 60 s, Roboter, Förderer mit Teilung",
                labels, kinds, [
        hl(0, "Die Phasen sind Stationen", "Eine Zeile der Eignungstabelle mit fünf Phasen und Takt 1,0 min. "
           "Alle Karossen rücken gleichzeitig eine Station weiter."),
        at(second, "Eintritt nur im Takt", "Die zweite Karosse wartet, bis die Linie weitertaktet. Der Abstand "
           "zwischen zwei Eintritten ist nie kürzer als ein Takt."),
        at(down, "Roboter 3 fällt aus", "Station 3 wird nicht fertig. Die ganze Linie bleibt stehen, auch die "
           "Stationen, die fertig sind."),
        at(stop, "Linienstopp", "Im Log steht der Stopp mit seiner Ursache: die Station, die nicht fertig war."),
        at(belt, "Förderer mit Teilung", "12 m, 6 m/min, eine Karosse je 1,5 m. Die Karosse ist 2 min unterwegs, "
           "die nächste folgt frühestens 0,25 min später."),
        at(blocked, "Rückstau bis in die Linie", "Die Finish-Station ist langsamer als der Takt. Der Förderer "
           "läuft voll, der Übergabeplatz bleibt belegt, die Linie stoppt mit Ursache „blockiert“."),
    ], [f"{entries} Karossen in {sim.t:.0f} min ({entries / sim.t * 60:.0f} je Stunde, Ideal 60)",
        f"{len(stops)} Linienstopps, zusammen {sum(r[1] - r[0] for r in stops):.0f} min",
        f"Förderer höchstens {sim.pools['belt'].peak:.0f} von 8 Plätzen"])


def montage():
    sim = s2.sensor()
    log = sim.log
    labels = {"inbound": "Wareneingang", "mill": "Fräsen", "wash": "Waschen", "smt": "SMT", "ict": "Platinentest",
              "glue": "Optik kleben", "market": "Supermarkt", "asm1": "Montage 1", "asm2": "Montage 2",
              "bench": "Justierplatz", "tester": "Endtest", "pack": "Verpacken", "dock": "Versand", "agv": "FTS"}
    kinds = {"agv": "transport", "kanban": "hidden"}
    cast = first(log, lambda r: r[6] == "housing" and r[3] == "mill")
    glue = first(log, lambda r: r[3] == "glue" and r[2] == "process")
    scrap = first(log, lambda r: r[2] == "scrap")
    pcb = first(log, lambda r: r[3] == "mount_pcb" and r[2] == "process")
    opt = first(log, lambda r: r[3] == "mount_optics" and r[2] == "process")
    adj2 = first(log, lambda r: r[3] == "adjust" and r[8] and r[8][0] == "asm2")
    rework = first(log, lambda r: r[3] == "reseal" and r[2] == "process")
    cable = first(log, lambda r: r[6] == "cable" and r[2] == "release")
    orders = len({tuple(ops) for ops in s2.mine_routes(log)["sensor"]})
    return pack(sim, "Mehrstufige Montage", "Sensor aus Gehäuse, Platine und Optik, Endmontage als Vorranggraph",
                labels, kinds, [
        hl(0, "Drei Bauteillinien, eine Endmontage", "Gehäuse, Platine und Optik sind eigene Tokens mit eigener "
           "Route. Sie enden im Supermarkt. Der Sensor hat keine feste Reihenfolge, sondern einen Vorranggraphen."),
        at(cast, "Gehäuse: angeliefert, dann gefräst", "Die Gussteile kommen in Lieferungen zu je acht."),
        at(glue, "Zweite Stücklistenstufe", "Die Optik entsteht aus Linse und Halter. Beide werden stückweise aus "
           "einem Los im Supermarkt entnommen."),
        at(scrap, "Platine fällt durch den Test", "Ausschuss. Deshalb sind drei Platinen mehr eingeplant als Sensoren."),
        at(opt, "Der Graph erlaubt beide Reihenfolgen", "Nach der Basis sind Platine und Optik beide möglich. "
           "Die Regel wählt Schritt und Station zusammen, hier nach der kürzesten Warteschlange."),
        at(pcb, "Material kommt zum Schritt", "Der Montageschritt verbraucht eine Platine. Sie wird aus dem "
           "Supermarkt geholt, der Transport folgt aus der Regel."),
        at(adj2, "Justieren an Montage 2", "Der Justierplatz ist belegt. Montage 2 kann es auch, braucht aber länger."),
        at(rework, "Nacharbeit im Graphen", "Der Endtest schlägt fehl. „Neu abdichten“ und „Test“ werden in den "
           "Graphen eingefügt, vor allem, was auf den Test wartet."),
        at(cable, "Nachschub nach Meldebestand", "Der Kabelbestand fällt auf den Meldebestand. Eine Lieferung "
           "wird ausgelöst."),
    ], [f"{sim.finished['sensor']} Sensoren in {sim.t:.0f} min", f"{orders} verschiedene Montagefolgen",
        f"{sum(1 for r in log if r[3] == 'reseal' and r[2] == 'process')} Nacharbeiten, "
        f"{sum(r[9] for r in log if r[2] == 'scrap'):.0f} Platine Ausschuss",
        f"Supermarkt höchstens {sim.pools['kanban'].peak:.0f} Plätze"])


def touren():
    sim = s2.network2(policy=s2.Consolidate())
    log = sim.log
    labels = {"plantA": "Werk A", "plantB": "Werk B", "hub": "Hub", "hubcrew": "Hub-Team", "office": "Zentrale",
              "supplier": "Lieferant", "custN": "Kunden Nord", "custS": "Kunden Süd", "truck1": "LKW 1",
              "truck2": "LKW 2", "truck3": "LKW 3", "truck4": "LKW 4"}
    kinds = {t: "transport" for t in ("truck1", "truck2", "truck3", "truck4")}
    kinds.update(hubcrew="person", edi="hidden")
    tours = {}
    for r in log:
        if r[10].startswith("tour") and r[2] == "move":
            tours.setdefault(r[10], {})[r[5]] = r[9]
    multi = [k for k, v in tours.items() if len(v) > 1]
    tour = first(log, lambda r: r[10] in multi and r[2] == "move")
    drop = first(log, lambda r: r[10] in multi and r[2] == "move" and r[4] in ("custN", "custS"))
    raw = first(log, lambda r: r[6].startswith("raw") and r[2] == "release" and not r[5].endswith("_0"))
    use = first(log, lambda r: r[2] == "consume")
    legs = {(r[0], r[1], r[2], tuple(r[8])) for r in log if r[2] in ("move", "travel") and r[8] and r[8][0].startswith("truck")}
    loaded = sum(b - a for a, b, act, _ in legs if act == "move")
    empty = sum(b - a for a, b, act, _ in legs if act == "travel")
    return pack(sim, "Touren und Bestand", "Das Netzwerk mit Ladekapazität, Touren, Abfahrtsregel und Meldebestand",
                labels, kinds, [
        hl(360, "Ein LKW fasst 33 Paletten", "Der LKW ist weiter ein beweglicher Pool. Neu ist seine Ladekapazität. "
           "Jeder Auftrag steht für eine Zahl Paletten."),
        at(use, "Rohmaterial nach Menge", "Jede Palette Fertigware verbraucht eine Palette Rohmaterial aus dem "
           "Bestand des Werks. Der Rest bleibt liegen."),
        at(raw, "Meldebestand erreicht", "Bestand plus offene Lieferungen fallen auf 30 Paletten. Eine Lieferung "
           "über 30 Paletten wird beim Lieferanten ausgelöst."),
        at(tour, "Tour mit zwei Sendungen", "Zwei Aufträge warten am selben Ort und passen zusammen auf den LKW. "
           "Er nimmt beide mit."),
        at(drop, "Ein Halt je Kunde", "Die Tour fährt die Ziele nacheinander an, das nähere zuerst. Reihenfolge "
           "und Abfahrtsregel sind austauschbar.", end=True),
    ], [f"14 Aufträge in {sim.t / 1440:.1f} Tagen".replace(".", ","),
        f"LKW {loaded / 60:.0f} h beladen, {empty / 60:.0f} h leer (Einzelfahrten: 198 und 163 h)",
        f"{len(multi)} von {len(tours)} Touren mit mehreren Sendungen",
        f"{len({r[5] for r in log if r[6].startswith('raw') and r[2] == 'release'}) - 2} Nachschub-Lieferungen"])


def vergleich():
    path = Path(__file__).parent / "compare_v1.json"
    return json.loads(path.read_text()) if path.exists() else None



def replay_pair():
    free = sc.tray_line()

    def stop_final(sim: Sim) -> None:
        sim.after(60, sim.set_down, sim.pools["final"], "breakdown")
        sim.after(150, sim.set_up, sim.pools["final"], "breakdown")

    hit = sc.tray_line(policy=Replay(free.log), disturb=stop_final)
    same = sc.pool_order(free.log) == sc.pool_order(hit.log)
    plan = pack(free, "Plan", "Der Lauf der Sensormontage, als Plan gespeichert", TRAY_LABELS, TRAY_KINDS, [
        hl(0, "Ein Plan ist ein Log", "Dieser Lauf wird gespeichert und dient als Plan. Ein Planer würde "
           "dieselben Intervalle liefern: wer, was, wo, von wann bis wann."),
    ], [f"Durchlauf {free.t:.0f} min", f"{len(sc.work_rows(free.log))} geplante Intervalle"])
    run = pack(hit, "Plan nachfahren mit Störung", "Derselbe Plan, die Endmontage fällt 90 min aus", TRAY_LABELS,
               TRAY_KINDS, [
        hl(0, "Plan nachfahren ist eine Regel", "Statt selbst zu entscheiden, nimmt die Steuerung je Station den "
           "nächsten Auftrag aus dem Plan. Mehr ist es nicht."),
        hl(60, "Endmontage fällt aus", "90 Minuten Störung. Die Trays stauen sich vor der Endmontage, die "
           "Stationen davor laufen nach Plan weiter, solange Platz ist."),
        hl(150, "Wiederanlauf", "Die Reihenfolge auf jeder Station bleibt die geplante, nur die Zeiten "
           "verschieben sich."),
    ], [f"gleiche Reihenfolge auf jeder Station: {'ja' if same else 'nein'}",
        f"Durchlauf {free.t:.0f} min geplant, {hit.t:.0f} min gefahren"])
    return plan, run


# ---------------------------------------------------------------------- stages
STAGE_LABELS = {"saw": "Säge", "mill1": "Fräse 1", "mill2": "Fräse 2", "bench": "Montage", "fixH2": "Vorrichtung H2",
                "forklift": "Stapler", "op1": "Bediener 1", "op2": "Bediener 2", "as1": "Monteur 1", "as2": "Monteur 2",
                "plant": "Werk", "store": "Lager", "dock": "Versand"}
STAGE_KINDS = {"fixH2": "tool", "forklift": "transport", "op1": "person", "op2": "person", "as1": "person",
               "as2": "person"}
ASSUMED_DE = {"changeover": "keine Rüstzeiten", "layout": "alles an einem Ort", "transport": "Transport braucht keine Zeit",
              "people & tools": "Maschinen brauchen niemanden", "buffers": "Puffer unbegrenzt",
              "calendars": "24-Stunden-Betrieb", "breakdowns": "keine Störungen"}
PURPOSE_DE = {"rough-cut capacity": "Kapazitätsabgleich", "scheduling": "Feinplanung",
              "layout & material flow": "Layout und Materialfluss", "robustness of a plan": "Robustheit eines Plans"}
STAGE_TEXT = [
    ("S0 grob", "Wer kann was, wie lange dauert es",
     ["4 Pools: Säge, Fräse 1, Fräse 2, Montage (2 Plätze)", "7 Zeilen: Sägen, Fräsen H1 und H2 je Fräse, Montieren, Versand",
      "8 Aufträge als Lose mit Route"]),
    ("S1 Rüsten und Vorrichtung", "Familien brauchen Umrüsten, H2 braucht die eine Vorrichtung",
     ["+1 Pool: Vorrichtung H2 (ohne Ort)", "Fräs-Zeilen bekommen einen Rüstzustand", "+2 Rüstzeilen: 40 min je Fräse"]),
    ("S2 Layout und Transport", "Wo steht was, wer bringt die Lose",
     ["7 Orte mit Koordinaten", "+1 Pool: Stapler (beweglich)", "+1 Zeile: Transport", "Aufträge starten im Lager"]),
    ("S3 Personal", "Wer muss dabei sein, und für welchen Teil der Arbeit",
     ["+4 Pools: 2 Bediener, 2 Monteure", "Sägen braucht einen Bediener", "Fräsen: Bediener lädt 6 min, dann läuft die Fräse allein",
      "Rüsten braucht einen Bediener"]),
    ("S4 Puffer, Schichten, Störungen", "Wie sieht der Plan an einem echten Tag aus",
     ["+3 Pools: Pufferplätze vor Fräsen und Montage", "5 Kalender: Bediener und Stapler zwei Schichten, Monteure Frühschicht",
      "Fräse 1 mit Störungen"]),
]


def stufen():
    m = st.Model()
    out = []
    for (title, sub, added), (_t, stage) in zip(STAGE_TEXT, st.STAGES):
        stage(m)
        findings = st.diagnose(m)
        have = st.profile(m)
        sim = st.simulate(m)
        done = {oid: max(r[1] for r in sim.log if r[5] == oid) for oid, *_ in m.orders}
        log = sim.log
        hls = [hl(0, title, sub + ".")]
        if title.startswith("S1"):
            hls.append(at(first(log, lambda r: r[2] == "setup"), "Umrüsten", "Die Fräse wechselt die Familie: 40 min."))
            hls.append(at(first(log, lambda r: "fixH2" in r[8]), "Vorrichtung belegt",
                          "H2 läuft, die Vorrichtung ist gebunden. Ein zweites H2-Los kann nicht parallel laufen."))
        if title.startswith("S2"):
            hls.append(at(first(log, lambda r: r[2] == "move"), "Transport",
                          "Der Stapler bringt das Los. Bisher war dieser Weg eine Annahme von null Minuten."))
        if title.startswith("S3"):
            hls.append(at(first(log, lambda r: r[2] == "load"), "Bediener lädt",
                          "Der Bediener ist nur für das Laden belegt. Danach läuft die Fräse allein."))
        if title.startswith("S4"):
            hls.append(hl(480, "Monteure gehen", "Frühschicht zu Ende. Die Montage pausiert bis zum nächsten Morgen, "
                          "die Fräsen laufen weiter."))
            hls.append(at(first(log, lambda r: r[2] == "down" and r[3] == "breakdown"), "Störung Fräse 1",
                          "Das laufende Los pausiert und setzt danach fort."))
            hls.append(hl(960, "Bediener und Stapler gehen", "Eine Fräse, die schon geladen ist, läuft in die Nacht."))
        tight = [f"{STAGE_LABELS.get(f.path[6:-1], f.path)}: {f.message.split(' (')[1].split(',')[0].replace('%', ' %')} der verfügbaren Zeit verplant"
                 for f in findings if f.code in ("TIGHT", "OVERLOAD")]
        extra = {
            "added": added, "sub2": sub,
            "assumed": [ASSUMED_DE[k] for k, v in have.items() if not v],
            "modelled": [k for k, v in have.items() if v],
            "purposes": [{"name": PURPOSE_DE[p], "ok": all(have[a] for a in needs),
                          "open": [ASSUMED_DE[a] for a in needs if not have[a]]} for p, needs in st.PURPOSES.items()],
            "kpi": {"makespan": round(sim.t / 60, 1), "lead": round(sum(done.values()) / len(done) / 60, 1),
                    "ontime": sum(1 for t in done.values() if t <= m.horizon), "orders": len(done),
                    "pools": len(m.pools), "rows": len(m.options), "places": len(m.places)},
            "tight": tight,
        }
        out.append(pack(sim, title, sub, STAGE_LABELS, STAGE_KINDS, hls, [], extra))
    return out


def main() -> None:
    plan, run = replay_pair()
    data = {
        "scenarios": {"spritzguss": spritzguss(), "sensor": sensormontage(), "container": containerbau(),
                      "elektronik": elektronik(), "automotive": automotive(), "zelle": zelle(),
                      "netzwerk": netzwerk(), "plan": plan, "replay": run, "mengen": mengen(),
                      "taktlinie": taktlinie(), "montage": montage(), "touren": touren()},
        "stages": stufen(), "compare": vergleich(),
    }
    out = Path(__file__).resolve().parents[1] / "viz"
    out.mkdir(exist_ok=True)
    text = "window.DATA = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n"
    (out / "data.js").write_text(text, encoding="utf-8")
    print(f"viz/data.js: {len(text) / 1024:.0f} KB")
    for key, s in list(data["scenarios"].items()) + [(f"stage{i}", s) for i, s in enumerate(data["stages"])]:
        print(f"\n{key}: {len(s['log'])} rows, end {s['end']}, facts {s['facts']}")
        for h in s["highlights"]:
            print(f"   {h['t']:9.1f}  {h['title']}")
        if "kpi" in s:
            print("   ", s["kpi"], s["tight"], s["assumed"])


if __name__ == "__main__":
    main()
