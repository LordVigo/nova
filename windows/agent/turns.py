"""Gespraechsregeln ohne Modelle: Ist der Satz zu Ende? Ist ein Einwurf eine Unterbrechung? Ist das ein Ja?"""

from __future__ import annotations

import re
from collections.abc import Callable
from difflib import SequenceMatcher, get_close_matches
from typing import Any, Literal

Patience = Literal["quick", "balanced", "patient"]
Verdict = Literal["wait", "ignore", "backchannel", "interrupt"]

# Sekunden Stille bis zur Antwort: Satz fertig, unklar, mitten im Satz. Woher die Werte kommen, steht in docs/messungen.md.
WAIT: dict[Patience, tuple[float, float, float]] = {
    "quick": (0.4, 0.9, 1.6),
    "balanced": (0.6, 1.1, 2.0),
    "patient": (0.9, 1.6, 2.8),
}
_UNSURE, _SURE = 0.5, 0.93  # Bereich, in dem das Tonfall-Modell unsicher ist

# Nur Woerter, mit denen kaum ein deutscher Satz endet. „an“, „auf“, „mit“ oder „das“ fehlen deshalb.
_OPEN_WORDS = frozenset(
    """und oder aber weil dass denn wenn ob sondern sowie damit obwohl während bevor nachdem falls sobald
    im am vom zum zur beim ins ans für von gegen ohne bis seit wegen trotz über
    den dem des eine einen einem einer eines mein meine meinen meinem meiner deine deinen deinem deiner
    seine seinen seinem unser unsere unseren welche welcher welches welchen
    äh ähm hm also sozusagen quasi beziehungsweise sehr zwischen""".split()
)

_BACKCHANNEL = frozenset(
    """mhm hm hmm mh mm m him hemm aha ah oh ach so achso ja jaja jo jep jup jawohl genau okay ok gut klar stimmt richtig
    verstehe verstanden alles schön super cool krass echt wow toll interessant natürlich sicher eben na sehr spannend
    uh huh yeah""".split()
)
_HUM = frozenset("mhm hm hmm mh mm m him hemm aha ah oh".split())
_HUSH = frozenset("stopp stop halt warte wart moment ruhe still leise genug reicht aufhören pause".split())
_AT_ONCE = _HUSH | {"nein", "nee", "nö"}
_ENOUGH = 0.55  # Sekunden Stimme, ab denen ein Entwurf mehr sein kann als ein Missverstaendnis
_HUSH_FILL = frozenset("mal bitte kurz okay ok jetzt einen kleinen sei hör auf das danke ja nein du".split())
_STOP = frozenset(
    """stopp stop halt warte wart moment nein nee nö quatsch falsch entschuldigung entschuldige sorry aber doch
    was wie wer wo wann warum wieso weshalb wozu welche welcher welches hey hallo ruhe leise genug danke reicht
    aufhören pause""".split()
)
_YES = frozenset("ja jo jep jup jawohl klar okay ok gerne gern genau richtig passt einverstanden bestätigt freigegeben unbedingt".split())
_YES_FILL = frozenset(
    """mach mache machs tu tue das es so bitte doch mal du kannst darfst ist in ordnung gut leg los trag schick ab
    speicher speichere sende sicher natürlich absolut super alles sehr einfach jetzt gleich
    weiter alle sie ihn trage ein lösch lösche schicke lege an""".split()
)
_NO = frozenset("nein nee nö nicht stopp stop abbrechen lass falsch warte moment niemals kein keine".split())
_NO_FILL = frozenset(
    """danke dank vielen ist das es schon gut alles okay ok muss musst brauchst brauche brauchen du ich nötig sein mal jetzt gerade erstmal bitte mir egal passt so
    ach lieber noch reicht merke selbst selber wichtig doch auch mich zu notieren aufschreiben""".split()
)
_THANKS = frozenset("danke dank dir vielen schön super gut sehr okay ok prima perfekt toll klasse alles klar passt genau ja".split())
_CHANGE = frozenset("aber statt sondern lieber anstatt außer erst später anders".split())

_CHEER = _BACKCHANNEL | frozenset("danke dank dir vielen prima klasse perfekt spitze mach mache weiter so nur ruhig lass zeit bitte dann".split())

_DONE = (
    "notiert eingetragen gespeichert erstellt angelegt verschickt gesendet geschickt gelöscht verschoben hinzugefügt "
    "abgeschickt gebucht reserviert erledigt beauftragt weitergeleitet aktualisiert geändert gestartet"
)
# „Der Mond ist 384400 Kilometer entfernt“ behauptet nichts, „Ich habe den Termin entfernt“ schon.
# Was 1676 angelegt wurde, war nicht der Agent.
_CLAIM = re.compile(
    rf"\b((habe?|ist|sind|wurden?(?![^.!?]*(?<!auf )\b1\d{{3}}\b(?! ?(Euro|€))))\b[^.!?]*\b({'|'.join(_DONE.split())})|habe?\b[^.!?]*\bentfernt)\b", re.IGNORECASE
)
# „Super, dann ist das ja erledigt“ meint den Nutzer.
_REMARKED = re.compile(r"\bdann (ist|sind)\b[^.!?,]*\b(ja|auch|schon|endlich)\b[^.!?,]*\berledigt\W*$", re.IGNORECASE)
_NOT_CLAIMED = re.compile(r"\b(nicht|nichts|kein\w*|noch nie|soll|sollen|kann|könnte|du|dein\w*|wenn|falls|ob)\b", re.IGNORECASE)
_ASKS = re.compile(
    r"^\W*(alles klar|okay|klar|gerne?)?\W*(soll|darf) ich\b[^.!?]*\b"
    r"(speichern|eintragen|anlegen|notieren|erstellen|löschen|verschicken|abschicken|schicken|senden|verschieben|hinzufügen|ändern|buchen)\b",
    re.IGNORECASE,
)
_PROMISE = re.compile(
    r"^\W*(ich|moment|sekunde|einen|alles klar|okay|klar|gerne?)\b[^?]*\b"
    r"(schaue?|gucke?|sehe\b[^?.!,]*\b(nach|an)(?=\W*$|,)|suche|prüfe|rufe|frage\b(?! mich)[^?.!,]*\b(ab|nach|an)|hole|erstelle|trage|speichere|lege|starte|lasse|notiere|schicke|sende|lösche)\b[^?]*$",
    re.IGNORECASE,
)


# Womit der Agent sagt, was er als Naechstes tut: „Jetzt öffne ich …“, „Ich schaue kurz in deinen Kalender“. Mit „sehen“ nur samt „nach“ oder „an“, denn
# „Ich sehe drei Termine“ ist schon das Ergebnis.
_DOING = (
    r"lese|lade|öffne|suche|hole|prüfe|überprüfe|rufe|frage|vergleiche|erstelle|trage|speichere|lege|starte|notiere|schreibe|schicke|sende|lösche|ändere|"
    r"verschiebe|ergänze|aktualisiere|füge|nehme|nutze|benutze|verwende|gehe|kümmere|versuche|ermittle|sammle|fasse|stelle|mache"
)
_ANNOUNCES = re.compile(
    rf"\bich (gleich |jetzt |nun |noch |mal |kurz )*({_DOING})\b|\b({_DOING}) ich\b|"
    r"\b(ich sehe|sehe ich)\b[^.!?]*\b(nach|an|hinein|rein|durch)(?=\W*$|[.!,])|\b(ich (schaue?|gucke?)|(schaue?|gucke?) ich)\b",
    re.IGNORECASE,
)
_OFFERED = re.compile(r"\bgerne?\b|\b(später|nachher|melde mich|im hintergrund)\b", re.IGNORECASE)
_NOT_ANNOUNCES = re.compile(
    r"\b(nicht|nichts|kein\w*|wenn|falls|sobald|möchtest|willst|soll|sollen|kann|könnte|würde)\b|, dass\b|\?|"
    r"\bnehme\b[^.!?]*\b(an|als)\b|\bgehe\b[^.!?]*\bdavon aus\b|\bmache\b[^.!?]*\b(schluss|pause)\b",  # „Dann nehme ich das als erledigt“ ist das Ende.
    re.IGNORECASE,
)


# „Okay, dann lasse ich das“ und „Ich notiere das nicht“ sagen nichts zu.
_REFUSED = re.compile(
    r"\blasse (ich )?(das|es|dich)\b|\b(notiere|speichere|erstelle|trage|lege|schicke|sende|lösche|starte)\b[^.!?,]*\b(nicht|nichts|kein\w*)\b",
    re.IGNORECASE,
)


def words(text: str) -> list[str]:
    return re.findall(r"[a-zäöüß0-9]+", text.lower())


# --- Ist der Satz zu Ende? --------------------------------------------------


def sounds_open(text: str) -> bool:
    """Bricht der erkannte Text mitten im Satz ab? Die Spracherkennung setzt dann „…“ oder laesst den Punkt weg."""
    if ends_laughing(text):  # Nach einem Lachen fehlt der Punkt auch so.
        return False
    text = text.strip().rstrip("\"“”»«'")
    found = words(text)
    return bool(found) and (found[-1] in _OPEN_WORDS or text.endswith("...") or text[-1] not in ".!?")


def wait_seconds(tone: float, text: str, patience: Patience = "balanced") -> float:
    """Wie lange soll es still sein, bevor der Agent antwortet? `tone` ist die Schaetzung aus dem Tonfall (0 bis 1)."""
    done, unsure, unfinished = WAIT[patience]
    if sounds_open(text):
        return unfinished if tone < _SURE else unsure
    sure = min(1.0, max(0.0, (tone - _UNSURE) / (_SURE - _UNSURE)))
    return unsure + (done - unsure) * sure


# --- Der Nutzer spricht, waehrend der Agent spricht ---------------------------


def is_echo(heard: list[str], spoken: list[str]) -> bool:
    """Hat das Mikrofon nur den Agenten selbst aufgenommen? Auch verhoerte Woerter wie „Feuerwelle“ statt „Feuerbälle“ zaehlen."""
    if not heard or not spoken:
        return False
    meant = [next(iter(get_close_matches(word, spoken, 1, 0.75)), word) for word in heard]
    blocks = SequenceMatcher(None, meant, spoken, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks) / len(heard) >= 0.7


def cheers(text: str) -> bool:
    """Nur „danke“, „super“ oder „mach weiter“: Wer das sagt, waehrend der Agent an einem Auftrag arbeitet, will ihn nicht aufhalten."""
    heard = words(text)
    return bool(heard) and all(word in _CHEER for word in heard) and ("lass" not in heard or "zeit" in heard)


def judge_overlap(text: str, *, voiced: float, final: bool, spoken: str = "", asked: bool = False, strict: bool = False, working: bool = False) -> Verdict:
    """Einwurf einordnen.

    `voiced` Sekunden Stimme bisher, `final` ob der Nutzer schon wieder schweigt, `spoken` was der Agent zuletzt gesagt hat, falls es ein
    Echo sein koennte, `asked` ob er gerade eine Frage gestellt hat, `strict` fuer Lautsprecher mit viel Echo, `working` ob er noch an einem
    Auftrag arbeitet.
    """
    heard = words(text)
    if not heard or is_echo(heard, words(spoken)):
        return "ignore" if final else "wait"
    if only_laughs(text) or (working and not asked and cheers(_LAUGHS.sub(" ", text))):  # Wer ueber sie lacht, will weiter zuhoeren.
        return "backchannel" if final else "wait"
    heard = words(_LAUGHS.sub(" ", text))  # „Haha, ja“ ist nicht mehr als „ja“, und „haha, stopp“ nicht weniger als „stopp“.
    # Aus einer Silbe macht die Spracherkennung gern „Das ist gut.“. So frueh zaehlt deshalb nur ein klares „Stopp“ oder „Nein“.
    if not final and voiced < _ENOUGH:
        return "interrupt" if any(word in _AT_ONCE for word in heard) else "wait"
    if all(word in _BACKCHANNEL for word in heard):
        if not final:
            return "wait"
        return "interrupt" if asked else "backchannel"
    if any(word in _STOP for word in heard):
        return "interrupt"
    if len(heard) >= 3:
        return "interrupt"
    if not final:
        return "wait"
    # Ein einzelnes kurzes Wort ist meist ein falsch verstandenes „mhm“.
    if strict or (len(heard) == 1 and voiced < 0.45):
        return "backchannel"
    return "interrupt"


_LAUGH = r"\b(?:h([aie])(?:[\W_]{0,3}h\1)+|ahaha(?:ha)*)h?\b"  # „haha“, „Ha, ha!“, „hihihi“, aber nicht „aha“, „Hahn“ oder ein einzelnes „ha“
_LAUGHS, _ENDS_LAUGHING = re.compile(_LAUGH, re.IGNORECASE), re.compile(_LAUGH + r"[\W_]*$", re.IGNORECASE)


def laughs(text: str) -> bool:
    return _LAUGHS.search(text) is not None


def ends_laughing(text: str) -> bool:
    return _ENDS_LAUGHING.search(text[-60:]) is not None  # In einem langen Text voller „ha“ suchte das Muster sonst Sekunden.


def only_laughs(text: str) -> bool:
    return laughs(text) and not words(_LAUGHS.sub(" ", text))


def only_hum(text: str) -> bool:
    """Nur „mhm“ oder „aha“: Darauf erwartet niemand eine Antwort."""
    heard = words(text)
    return bool(heard) and all(word in _HUM for word in heard)


def only_hush(text: str) -> bool:
    """Nur „Stopp“, „warte mal“ und Aehnliches: Dann ist Zuhoeren die richtige Antwort."""
    heard = words(text)
    return any(word in _HUSH for word in heard) and all(word in _HUSH or word in _HUSH_FILL for word in heard)


# --- Freigaben und Behauptungen ---------------------------------------------


def approval(text: str) -> bool | None:
    """Eindeutiges Ja oder Nein. Alles andere ist None und fuehrt nichts aus."""
    heard = words(text)
    if not heard or any(word in _CHANGE for word in heard):
        return None
    if text.rstrip(" \"“”»«").endswith("?") or (heard[0] in ("ist", "passt", "stimmt", "geht") and heard[1:2] == ["das"]):
        return None  # „Ist das richtig?“ ist eine Rueckfrage. Das Fragezeichen kann der Spracherkennung entgehen.
    if any(word in _NO for word in heard):
        return False if len(heard) <= 6 else None
    if "weiter" in heard and not any(word in _YES for word in heard):  # „Mach weiter“ allein kann auch heissen: ohne das.
        return None
    if len(heard) <= 8 and any(word in _YES or word in ("mach", "mache", "machs", "tu") for word in heard):
        return True if all(word in _YES or word in _YES_FILL for word in heard) else None
    return None


# --- Rund um das Notizbuch ----------------------------------------------------
#
# Das Modell ruft seine Werkzeuge fast immer selbst auf. Diese Regeln fangen den Rest ab: Hat der Nutzer etwas verlangt und das Modell tut nur
# so, wird der Aufruf erzwungen. Hat er nichts verlangt, faellt die Behauptung weg. Im Zweifel gilt: lieber nichts erzwingen.

_SENTENCES = re.compile(r"(?<=[.!?])\s+")
# Worte, die das Notizbuch oder eine Datei betreffen
_NOTEBOOK = re.compile(
    r"\b(notier\w*|notiz\w*|(merk|merke|schreib|schreibe) (dir|dirs|dir's|dir’s)|mitschreib\w*|mitzuschreiben|mitschrift|(doku|dokumentier|dokumentation|protokoll)\w*|dokumente?|"
    r"festhalte\w*|festhältst|festgehalten|festzuhalten|aufschreiben|aufschreibst|aufgeschrieben|aufzuschreiben|"
    r"datei\w*|herunterlad\w*|runterlad\w*|download|word|word-?\w*|pdfs?|excel\w*|zusammenfassung (kürzer|länger|ausführlicher)|"
    r"(?<!ich )(schreib|schreibe|schreibst)\b[^.!?]*\b(mit|auf)|hältst\b[^.!?]*\bfest|"
    r"((?<!\w )|(?<=\b(?:bitte|jetzt) )|(?<=\b(?:und|gut) )|(?<=\b(?:dann|also|okay) )|(?<=\bja ))halte?\b[^.!?]*\bfest|"  # nicht: „Das ist halt so“
    r"(schreibe?|setze?|packe?) [^.!?]*\bauf (die|meine|unsere) \w*liste|"
    r"(?<!ich )(trage? [^.!?]*\bunter\b[^.!?]*\bein|füge? [^.!?]*\bunter\b[^.!?]*\bhinzu)|"
    r"schreibe? (es |das |noch |bitte )*(rein|dazu)|"
    r"(ab)?speicher(e|st)? (bitte|das|es|dir|mal|ab|den|die|dass)|abspeichern|(du|bitte)\b[^.!?,]{0,25}\bspeichern|"
    r"merke? (es|das) dir|(du dir|dass du)\b[^.!?]*\b(merken|merkst)|vermerk(e|st)?|leg\w* [^.!?]*\bthema\b[^.!?]*\ban|"
    r"aufhören zu schreiben|weitermachen|weiterarbeiten|weiterreden|weiterarbeit|vergiss (das|es) nicht)\b",
    re.IGNORECASE,
)
_WELL = r"^\W*((und|also|sag mal|okay|ok|ja|gut|super|danke),? )?"
# Fragt der Nutzer, ob etwas schon geschehen ist oder ob es geht? „Kannst du das notieren?“ gehoert nicht dazu.
_ASKED_BACK = re.compile(
    _WELL + r"(hast du|haben wir|hattest du|hatten wir|(ist|sind) (das|es|alles|die|der)\b[^.!]*\?|wie (funktioniert|geht|schreibt|erstellt|macht) |"
    r"schreibst du (noch|gerade|eigentlich|schon|immer noch)\b|kannst du (auch|eigentlich)\b(?![^.!?]*\b(noch|notieren|aufschreiben|festhalten|das|dazu|davon|daraus|draus)\b))",
    re.IGNORECASE,
)
# Fragen nach dem Inhalt. Dafuer soll das Modell nachsehen, aber nichts aufschreiben.
_QUESTION = re.compile(_WELL + r"(was|wer|wen|wem|wo|wann|warum|wieso|weshalb|wie|welche[rmns]?|ist|sind|steht|stehen|siehst du)\b(?! nicht\W*$)[^.!]*\?", re.IGNORECASE)
_ORDERS = r"notier(en|e|st)|aufschreib(en|st)|aufzuschreiben|festhalten|festzuhalten|dokumentier(en|e|st)|mitschreiben|mitzuschreiben|speichern"
_FORBIDS = re.compile(
    rf"\b(nicht|nichts|keine?)\b(?:(?!\b(dass|vergess\w*|bitte|kannst|könntest)\b)[^.!?,:])*\b({_ORDERS})\b(?![^.!?]*\?)|"
    r"\b(notier\w*|schreib\w*|merke?|halte?|dokumentier\w*|speicher\w*)( (dir|das|es|mir|davon|bitte|jetzt|mal|aber|lieber))* (nicht|nichts)\b(?! (nur|vergessen))|"
    r"\b(mach\w*|brauche?|will|möchte|bitte)\b[^.!?,]*\bkeine? notiz\w*|\bnicht (ins notizbuch|in die notizen|notiert werden)\b|\bnicht,? dass du\b[^.!?]*\b(notierst|aufschreibst|festhältst)\b",
    re.IGNORECASE,
)
_NOT_FORBIDS = re.compile(
    r"\b(ich kann|kann ich|(kannst|könntest|willst|magst) du)\b|\bvergiss\b[^.!?]*\bnicht\b|\baber (notier|schreib|halt)|"
    r"^\W*(\w+ )?(notiere?|schreibe?|merke?) (dir |bitte |mal |auf )*,? ?dass\b",
    re.IGNORECASE,
)

_KEEPING = r"notiert|aufgeschrieben|mitgeschrieben|festgehalten|dokumentiert|vermerkt|abgespeichert|gespeichert|eingetragen|erfasst"
_CHANGING = (
    r"erstellt|angelegt|gelöscht|hinzugefügt|erledigt|aktualisiert|geändert|entfernt|verschoben|ergänzt|ersetzt|gekürzt|überarbeitet|korrigiert|gestrichen|"
    r"angepasst|beendet|aufgehört|zusammengefasst|gemerkt"
)
# „Das habe ich notiert“, „Ist notiert“, „Ich schreibe das auf“. „Ich merke mir das“ nicht: Im Verlauf findet er es wieder.
_KEPT = re.compile(
    rf"\b(ich habe?|habe? ich)\b[^.!?,]*\b({_KEEPING})\b|^\W*(\w+ \w+, |\w+, )?((das|es|alles) )?(ist )?(schon )?({_KEEPING})\W*$|"
    r"\b(ich (notiere|dokumentiere|vermerke|schreibe? (mir )?(das|es|alles) auf|halte (das|es|alles) fest)|(notiere|dokumentiere|vermerke) ich)\b",
    re.IGNORECASE,
)
# Dazu alles, was der Agent sonst am Notizbuch tut oder getan haben will
_NOTED = re.compile(
    rf"\b(ich habe?|habe? ich)\b[^.!?,]*\b({_CHANGING})\b|\b(ist|sind)\b[^.!?,]*\b(notiert|vermerkt)\W*$|"
    r"\bich\b(?:(?!\bich\b)[^.!?])*\b(mitschreib\w*|schreibe?\b[^.!?]*\b(mit|auf)|halte?\b[^.!?]*\bfest|höre?\b[^.!?]*\bauf|"
    r"notiere?|merke mir|dokumentiere?|erstelle?|korrigiere?|ändere?|streiche?|ergänze?|überarbeite|kürze)\b|"
    r"\b(merke ich|schreibe? ich\b[^.!?]*\b(mit|auf)|höre? ich\b[^.!?]*\bauf|halte? ich\b[^.!?]*\bfest)\b",
    re.IGNORECASE,
)
# Nach einem ausdruecklichen Auftrag zaehlt noch mehr: „Mache ich“, „Die Datei ist erstellt“. Nicht: „In dem Dokument ist festgehalten, dass …“
_AGREED = re.compile(
    rf"(^(?!\W*(\w+, )?(in|im|auf|laut|hier|dort|da|darin|oben|unten|links|rechts)\b)[^.!?]*\b(ist|sind)\b|"
    rf"\b(punkt|notiz\w*|eintrag|datei|thema|dokument|pdf|tabelle|liste|zusammenfassung|das|es|alles) wurden?\b)[^.!?]*\b({_KEEPING}|{_CHANGING})\b|"
    r"\bich schreibe\b[^.!?]*\b(als|pdf\S*|\w*datei)\b|\bmache? ich(?=\W*$| sofort| gleich| gern)|"
    rf"\bhab(e|['’]?s)?\b[^.!?,]*\b({_KEEPING}|{_CHANGING}|gemacht|geschrieben|\w*ausgenommen|gesetzt|gepackt)\b|"
    r"\b(steht|stehen|ist|sind) (jetzt|nun)\b[^.!?]*\b(drin|notizbuch|notizen|\w*liste)\b|"
    r"^\W*(\w+ \w+, |\w+, )?(erledigt|wird gemacht|steht drin|unter \w+ notiert)\W*$|"
    r"\b(pdf|\w*datei|dokument|tabelle|zusammenfassung)\b[^.!?,]*\b(ist|steht|liegt)\b[^.!?,]*\b(fertig|bereit)\b|"
    r"\bich (setze|packe)\b[^.!?,]*\bauf (die|deine|eure) \w*liste\b|"
    r"\bich mache\b[^.!?,]*\b(ein|eine|das|die|als) (\w+ )?(pdf|[\w-]*datei|tabelle)\b|"
    r"\bich fasse\b[^.!?,]*\b(in|als) (eine[rmn]? |ein )?(\w+ )?(pdf|[\w-]*datei|tabelle)\b|"
    r"\bich (mache|bereite)\b[^.!?,]*\b(pdf|\w*datei|dokument|tabelle|zusammenfassung)\b[^.!?,]*\b(fertig|vor)\b",
    re.IGNORECASE,
)
_DENIED = re.compile(r"\b(nicht|nichts|kein\w*|nie)\b", re.IGNORECASE)
_NOT_KEPT = re.compile(r"\b(soll|sollen|kann|könnte|würde|wenn|falls|sobald|möchtest|willst|magst)\b|\?", re.IGNORECASE)
_MAY_CLAIM = re.compile(r"\b(ich habe?|habe? ich)\b[^.!?,]*$", re.IGNORECASE)


def names_notebook(text: str) -> bool:
    """Geht es in dem Satz des Nutzers ueberhaupt um Notizen oder Dateien, sei es als Auftrag oder als Frage?"""
    return bool(_NOTEBOOK.search(text))


def about_notebook(text: str) -> bool:
    """Soll das Modell dafuer zum Notizbuch greifen? „Hast du das notiert?“ kann es auch so beantworten."""
    return names_notebook(text) and not _nothing_but(text, _ASKED_BACK.match)


# „Mit welchem Modell läufst du gerade?“, „Ist Muse schon bereit?“ Über Modelle allein darf jeder reden, etwa über das einer Waschmaschine.
_MODEL = re.compile(r"\b(\w*modell(e|en|s)?|llms?|ki|gemma|muse)\b", re.IGNORECASE)
_IN_USE = re.compile(
    r"\b(bist|läufst|läuft|nutzt|benutzt|verwendest|antwortest|antwortet|arbeitest|sprichst|denkst|rechnet|steckt|geladen|bereit|aktiv|(spreche|rede) ich)\b",
    re.IGNORECASE,
)


def asks_for_model(text: str) -> bool:
    """Geht es in dem Satz des Nutzers darum, welches Sprachmodell gerade antwortet?"""
    return any(_MODEL.search(sentence) and _IN_USE.search(sentence) for sentence in _SENTENCES.split(text))


_WORDING = re.compile(
    r"\b(formulier\w*|übersetz\w*|was heißt|wie (sage?|schreibe?) ich|"
    r"(?<!ich )(schreib\w*|entwirf|diktier\w*)\b[^.!?]*\b(nachricht|antwort|\w*mail|brief|sms))\b",
    re.IGNORECASE,
)


def wants_wording(text: str) -> bool:
    """Soll der Agent einen Text im Namen des Nutzers vorschlagen?"""
    return bool(_WORDING.search(text))


def only_asks(text: str) -> bool:
    """Will der Nutzer nur etwas wissen? Dann ist nichts aufzuschreiben."""
    return _nothing_but(text, lambda sentence: _ASKED_BACK.match(sentence) or _QUESTION.match(sentence))


def forbids_note(text: str) -> bool:
    """„Das brauchst du nicht zu notieren“, aber nicht „Ich kann es gerade nicht aufschreiben, mach du das“"""
    return _nothing_but(text, lambda sentence: _FORBIDS.search(sentence) and not _NOT_FORBIDS.search(sentence))


def _nothing_but(text: str, fits: Callable[[str], Any]) -> bool:
    """Trifft es auf einen Satz zu, ohne dass ein anderer etwas fuers Notizbuch verlangt? „Hast du kurz Zeit? Notier dir …“"""
    fitting = [(sentence, bool(fits(sentence))) for sentence in _SENTENCES.split(text)]
    return any(fit for _, fit in fitting) and not any(_NOTEBOOK.search(sentence) for sentence, fit in fitting if not fit)


def announces(text: str) -> bool:
    """Sagt der Agent, was er als Naechstes tut? Dann muss das Programm es vor dem Aufruf nicht noch einmal sagen."""
    return any(_ANNOUNCES.search(sentence) and not _NOT_ANNOUNCES.search(sentence) for sentence in _SENTENCES.split(text))


def only_announces(text: str) -> bool:
    """Kuendigt die Antwort nur den naechsten Schritt an? „Ich lese dir gern mehr vor“ ist dagegen ein Angebot, und nach einem Ergebnis folgt nichts mehr."""
    sentences = [part for part in _SENTENCES.split(text.strip()) if part]
    return 0 < len(sentences) <= 2 and announces(sentences[-1]) and not _OFFERED.search(sentences[-1]) and not _REFUSED.search(sentences[-1])


def refuses(text: str) -> bool:
    """Lehnt der Nutzer ein Angebot ab? „Nein, 700 Euro“ berichtigt dagegen etwas."""
    heard = words(text)
    return any(word in _NO for word in heard) and all(word in _NO or word in _NO_FILL for word in heard)


def only_thanks(text: str) -> bool:
    heard = words(text)
    return bool(heard) and all(word in _THANKS for word in heard)


def _affirms(pattern: re.Pattern[str], sentence: str) -> str:
    """Die Fundstelle, falls derselbe Satzteil sie nicht verneint: „Ich habe notiert, dass du keine Nüsse magst“ zaehlt."""
    for found in pattern.finditer(sentence):
        end = sentence.find(",", found.end())
        if not _DENIED.search(sentence, sentence.rfind(",", 0, found.start()) + 1, end if end >= 0 else len(sentence)):
            return found.group()
    return ""


def pretends_note(text: str) -> bool:
    """Behauptet der Agent, etwas aufgeschrieben zu haben? Fuer Runden, in denen niemand darum gebeten hat."""
    return any(_affirms(_KEPT, sentence) and not _NOT_KEPT.search(sentence) for sentence in _SENTENCES.split(text))


def may_pretend(text: str) -> bool:
    """Koennte der angefangene Satz noch darauf hinauslaufen?"""
    return bool(_MAY_CLAIM.search(text))


# „Soll ich mir das notieren?“
_OFFERS = re.compile(
    r"\b((soll|darf|kann) ich|(möchtest|willst|magst) du)\b[^.!?]*\b(notier\w*|aufschreib\w*|festhalte\w*|dokumentier\w*|mitschreib\w*|vermerken?|notizbuch|notizen)\b[^.!?]*\?",
    re.IGNORECASE,
)
_MAY_OFFER = re.compile(r"\b((soll|darf|kann) ich|(möchtest|willst|magst) du)\b[^.!?]*$", re.IGNORECASE)


# „Soll ich in deinen Notizen nachsehen?“ und „Unter welchem Thema soll ich das notieren?“ brauchen eine Antwort.
_NEEDED = re.compile(
    r"^\W*(\w+ )?(was|wie|wo|wohin|welche\w*)\b|\b(aufhören|aufzuhören|beenden|stoppen|nachsehen|nachschauen|nachlesen|suchen|streichen|löschen)\b",
    re.IGNORECASE,
)


def offers_note(text: str) -> bool:
    return any(_OFFERS.search(sentence) and not _NEEDED.search(sentence) for sentence in _SENTENCES.split(text))


def may_offer(text: str) -> bool:
    """Koennte der angefangene Satz noch ein solches Angebot werden?"""
    return bool(_MAY_OFFER.search(text))


def claims_note(text: str, ordered: bool = True, writing: bool = False) -> bool:
    """Sagt der Agent zu, etwas zu notieren oder zu aendern, oder behauptet er es?

    `ordered`: Der Nutzer hat es in diesem Satz ausdruecklich verlangt. `writing`: Er schreibt gerade mit. Dann ist auch „Ich schreibe nicht mehr
    mit“ eine Zusage.
    """
    for sentence in _SENTENCES.split(text):
        if (_NOTED.search(sentence) if writing else _affirms(_NOTED, sentence)) or (
            ordered and _AGREED.search(sentence) and not _NOT_CLAIMED.search(sentence) and not _REMARKED.search(sentence)
        ):
            return True
    return pretends_note(text)


# --- Erinnerungen und Wecker ---------------------------------------------------

_SOMETIME = r"(um|in|ab|gegen|heute|morgen|übermorgen|später|nachher|gleich|jeden|täglich|am|\w*(abends?|mittags?|morgens|tag))"
_REMINDER = re.compile(
    r"(?<!ich )(?<!wir )\berinner(e|st|n)? (du )?(mich|uns)\b|\b(mich|uns)\b[^.!?,]*\b(erinnerst|weckst|aufweckst|wecken|aufwecken|wachklingeln)\b|"
    r"(?<!ich kann )(?<!ich konnte )(?<!kann ich )\b(mich|uns)\b(?! nicht\b)[^.!?,]*\berinnern\b(?! kann)|\bweck(e|st)? (du )?(mich|uns)\b|"
    r"\b(\w*wecker|timer|weckruf|weckzeit|erinnerung(en)?( an| für| um| stellen| ein)|(eine|die|meine|keine|welche|alle|deine) erinnerung(en)?)\b|"
    rf"\b(sag|sagst|gib|gibst) mir\b[^.!?]*\bbescheid\b|\b(sag|sagst) mir {_SOMETIME}\b|\b(dich|du dich)\b[^.!?,]*\bmelden\b|"
    rf"\bmeld(e|est)? (du )?dich\b[^.!?]*\b{_SOMETIME}\b|\bfrag(e|st)? (du )?mich\b[^.!?]*\b(um|in|heute|morgen|später|nachher)\b|"
    r"\bklopf(e|st)?\b[^.!?]*\ban\b|\bklingel(e|st|n)?\b",
    re.IGNORECASE,
)
# „Ich erinnere dich um drei“, „Dein Wecker ist gestellt“
_REMINDS = re.compile(
    r"\bich (erinnere|wecke) (dich|euch)\b|\b(erinnere|wecke) ich (dich|euch)\b|\b(ich klopfe|klopfe ich)\b[^.!?]*\ban\b|"
    r"\b(ich melde mich|melde ich mich|ich (sage|gebe) dir|(sage|gebe) ich dir)\b[^.!?]*\b(um|morgen|heute|in \w+ (minuten?|stunden?)|rechtzeitig)\b|"
    r"\b(der|dein|ein) (wecker|timer) (ist|steht|klingelt|läuft)\b|\b(die|deine) erinnerung (ist|steht|kommt|läuft)\b|"
    r"\bich (stelle|setze|lösche|verschiebe)\b[^.!?]*\b(wecker|timer|erinnerung\w*)\b|"
    r"\bhabe?\b[^.!?]*\b(wecker|timer|erinnerung)\b[^.!?]*\b(gestellt|eingestellt|eingetragen|gesetzt|angelegt|gelöscht|verschoben|notiert)\b|"
    r"\b(wecker|timer|erinnerung) (ist )?(gestellt|eingestellt|gesetzt|aktiv)\b",
    re.IGNORECASE,
)
_NOT_REMINDS = re.compile(r"\b(soll|sollen|kann|könnte|würde|wenn|falls|sobald|möchtest|willst|magst|nicht|kein\w*|leider|daran, dass)\b|\?", re.IGNORECASE)
_ACK = _THANKS | frozenset("gern gerne mache mach ich verstanden erledigt notiert geht wird gemacht".split())


def names_reminder(text: str) -> bool:
    """Geht es in dem Satz des Nutzers um eine Erinnerung oder einen Wecker?"""
    return bool(_REMINDER.search(text))


def about_reminder(text: str) -> bool:
    """Soll dafuer etwas gestellt oder geaendert werden? „Welche Wecker sind gestellt?“ ist nur eine Frage."""
    return any(_REMINDER.search(sentence) and not (_ASKED_BACK.match(sentence) or _QUESTION.match(sentence)) for sentence in _SENTENCES.split(text))


def promises_reminder(text: str) -> bool:
    """Sagt der Agent zu, den Nutzer zu erinnern oder zu wecken?"""
    return any(_REMINDS.search(sentence) and not _NOT_REMINDS.search(sentence) for sentence in _SENTENCES.split(text))


def only_confirms(text: str) -> bool:
    """„Alles klar, mache ich.“ Nach dem Satz des Programms ist das ueberfluessig."""
    heard = words(text)
    return bool(heard) and all(word in _ACK for word in heard)


_OPENING = re.compile(r"^(\s*)(Der|Die|Das|Den|Dem|Ein|Eine|Einen|Ich|Du|Wir|Ihr|Es|Und|Aber|Also|Dann|Damit|Dazu|Jetzt|Mit|Zu|Bei|Für|Wie|Was|Wenn|Wo|Da)\b")


def go_on(text: str) -> str:
    """Der Satz davor fiel weg, und vor ihm steht ein Komma: klein weiterschreiben."""
    return _OPENING.sub(lambda match: match[0].lower(), text)


# In „Super, dass es geklappt hat“ haengt der Rest am ersten Wort. Allein waere er kein Satz.
_EXCLAIMS = re.compile(
    r"^\s*(ach so|na ja|naja|ah|oh|ach|okay|klar|also|super|hm|tja|haha),\s+(?=\w)(?!(?:dass|wenn|falls|weil|ob|solange|sofern|sobald)\b)", re.IGNORECASE
)


def opening(text: str) -> str:
    """Der kurze Ausruf mit Komma, mit dem eine Antwort beginnt, oder nichts"""
    found = _EXCLAIMS.match(text)
    return found[1].lower() if found else ""


def without_opening(text: str) -> str:
    """Derselbe Satz ohne seinen Ausruf"""
    text = _EXCLAIMS.sub("", text, 1)
    return text[:1].upper() + text[1:]


def ends_sentence(text: str) -> bool:
    return bool(re.search(r"([.!?…][\"“”»«')]*|\n)\s*$", text))


# --- Behauptungen und Zusagen --------------------------------------------------


def claims_action(text: str) -> bool:
    """Behauptet der Satz, etwas sei erledigt?"""
    return any(
        _CLAIM.search(sentence) and not _NOT_CLAIMED.search(sentence) and not _REMARKED.search(sentence) for sentence in re.split(r"(?<=[.!?])\s+", text)
    )


def asks_to_act(text: str) -> bool:
    """Fragt der Satz nach Zustimmung zu einer Aenderung?"""
    return bool(_ASKS.match(text))


def only_promises(text: str) -> bool:
    """Kuendigt die Antwort nur an, gleich etwas zu tun, ohne es zu tun?"""
    sentences = [part for part in re.split(r"(?<=[.!?])\s+", text.strip()) if part]
    return 0 < len(sentences) <= 2 and bool(_PROMISE.match(sentences[-1])) and not _REFUSED.search(sentences[-1])
