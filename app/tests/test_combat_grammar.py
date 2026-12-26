"""What a line in a fight is read as, on an encounter written by hand (``combat_grammar``).

Kestrel, Lina and Ana stand on a gangway above a pit. A walking suit and a
flying blade are after them. How the engine plays what is read is tested in
``test_fight_lines``.
"""

from __future__ import annotations

import time
from dataclasses import replace

import pytest
from galdr.pkg.lang import load_lang
from galdr.story.combat_grammar import (
    ACTOR,
    IMPOSSIBLE,
    ITEM,
    NOTHING,
    ZONE,
    Fight,
    Known,
    Memory,
    Moment,
    Option,
    Outcome,
    Thing,
    Words,
    answer,
    read,
    settle,
    without_slots,
)

NAMES = {
    "sv-SE": {
        "kestrel": ("Kestrel",), "lina": ("Lina",), "ana": ("Ana",),
        "suit": ("servicedräkten", "dräkten", "rustningen"),
        "blade": ("skärdrönaren", "klingan", "drönaren", "svärdet"),
        "gangway": ("gångbanan", "gallret", "uppe"), "pit": ("reaktorgropen", "gropen", "konsolen"),
        "hammer": ("stridshammaren", "hammaren"), "bow": ("armborstet", "bågen"),
        "gel": ("medgel-injektorn", "medgelet", "sprutan"),
    },
    "en-GB": {
        "kestrel": ("Kestrel",), "lina": ("Lina",), "ana": ("Ana",),
        "suit": ("the service suit", "suit", "armour"),
        "blade": ("the cutter drone", "blade", "drone"),
        "gangway": ("the gangway", "walkway"), "pit": ("the reactor pit", "pit", "console"),
        "hammer": ("the war hammer", "hammer"), "bow": ("the crossbow", "crossbow"),
        "gel": ("the medgel injector", "medgel", "injector"),
    },
}
OWN = {
    "sv-SE": {"gel": ("Injicera medgel", "jag ger {{ slot.target }} medgel"),
              "stop": ("Slå på nödstoppet vid konsolen", "jag slår av strömmen", "nödstopp",
                       "jag stänger av dräkten vid konsolen", "jag drar i spaken")},
    "en-GB": {"gel": ("Inject medgel", "I give {{ slot.target }} medgel"),
              "stop": ("Hit the emergency stop at the console", "I cut the power",
                       "emergency stop", "I pull the lever")},
}
PARTY = ("kestrel", "lina", "ana")
FOES = ("suit", "blade")
MOST = 20


def _fight(locale: str = "sv-SE", speaker: str = "kestrel", *, items: tuple[str, ...] = ("hammer",),
           pit: tuple[str, ...] = (), hp: dict[str, int] | None = None,
           subdue: bool = True) -> Fight:
    """The encounter as one of them can speak of it.

    Args:
        locale: The language package.
        speaker: Whose turn it is.
        items: What they carry.
        pit: Who stands in the pit; the others are on the gangway.
        hp: The hit points of those who are hurt.
        subdue: Whether the ruleset lets a blow be meant to knock out.
    """
    words, names, hurt = load_lang(locale).pack.actions, NAMES[locale], hp or {}
    zone = {one: "pit" if one in pit else "gangway" for one in (*PARTY, *FOES)}
    things = [Thing(one, ACTOR, names[one], zone[one],
                    frozenset({"hurt" if one in hurt else "unhurt"}),
                    {"nearest": -(zone[one] != zone[speaker]),
                     **({"worst_hurt": MOST - hurt[one]} if one in hurt else {})})
              for one in (*PARTY, *FOES)]
    things += [Thing(one, ZONE, names[one]) for one in ("gangway", "pit")]
    things += [Thing(one, ITEM, names[one], marks=frozenset({"ranged"} if one == "bow" else ()))
               for one in ("hammer", "bow", "gel")]
    known, options = [], []

    def add(name: str, slots: dict[str, str], ways: list[tuple[str, ...]], reason: str = "") -> None:
        options.extend(Option("/".join([name, *held]), name, dict(zip(slots, held, strict=True)),
                              reason) for held in ways)

    for name in ("attack", "subdue", "move", "withdraw", "dodge", "pass_turn"):
        said = words[name]
        slots = {"attack": {"weapon": ITEM, "target": ACTOR}, "move": {"to": ZONE}}.get(
            {"subdue": "attack", "withdraw": "move"}.get(name, name), {})
        known.append(Known(name, without_slots((said.label, *said.examples)), tuple(said.verbs or ()),
                           slots, instead_of=said.instead_of or "",
                           when_said=tuple(said.when_said or ())))
        if name in ("move", "withdraw"):
            for one in ("gangway", "pit"):
                add(name, slots, [(one,)], "already_there" if one == zone[speaker] else "")
        elif not slots:
            add(name, slots, [()])
        elif name == "attack" or subdue:
            add(name, slots, [(item, foe) for item in items for foe in FOES if (
                name == "attack" and item == "bow")
                or (item == "hammer" and zone[foe] == zone[speaker])])
    if "gel" in items:
        known.append(Known("gel/inject", without_slots(OWN[locale]["gel"]),
                           tuple(words["use_item"].verbs or ()), {"target": ACTOR}, item="gel"))
        add("gel/inject", {"target": ACTOR}, [(one,) for one in PARTY])
    known.append(Known("stop", without_slots(OWN[locale]["stop"]), fixed=True))
    if zone[speaker] == "pit":
        add("stop", {}, [()])
    return Fight(speaker, tuple(things), tuple(known), tuple(options))


def _with_orders(fight: Fight, locale: str = "sv-SE") -> Fight:
    """The encounter with a blow at whoever leaves as something that can be ordered."""
    options = {}
    for one in fight.options:
        if one.action in ("attack", "subdue") and one.slots["weapon"] != "bow":
            for slots in (one.slots, {"weapon": one.slots["weapon"]}):
                ident = "/".join(["order", one.action, *slots.values()])
                options[ident] = Option(ident, one.action, slots)
    return replace(fight, moments=(Moment(
        "leaves", tuple(load_lang(locale).order("leaves").verbs), "target",
        tuple(one for one in fight.actions if one.id in ("attack", "subdue")),
        tuple(options.values())),))


def _words(locale: str = "sv-SE") -> Words:
    return Words(load_lang(locale).pack.matcher)


def _read(line: str, *args, memory: Memory | None = None, **kwargs) -> str:
    """What a line comes to, in a word: a choice's id, or how the reading ended."""
    locale = args[0] if args else "sv-SE"
    found = read(line, _fight(*args, **kwargs), _words(locale), memory or Memory())
    if found.outcome == Outcome.ASK:
        return f"which {found.slot or 'action'}"
    return found.option or found.outcome.value


ON_BLADE = Memory("blade", "hammer")
IN_THE_PIT = {"pit": ("kestrel", "suit")}
WITH_GEL = {"speaker": "ana", "items": ("hammer", "gel")}


@pytest.mark.parametrize(("line", "expected", "place"), [
    ("Jag slår klingan med hammaren", "attack/hammer/blade", {}),
    ("Jag skjuter på dräkten", "attack/bow/suit", {"speaker": "lina", "items": ("bow",)}),
    ("Jag ger Lina medgel", "gel/inject/lina", {"speaker": "ana", "items": ("hammer", "gel")}),
    ("Jag slår den igen", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("Jag anfaller", "which target", {}),
    ("Jag slår den skadade", "attack/hammer/blade", {"hp": {"blade": 4}}),
    ("Jag slår den svagaste", "attack/hammer/suit", {"hp": {"blade": 14, "suit": 2}}),
    ("Jag slår den närmaste", "attack/hammer/blade", {"pit": ("suit",)}),
    ("Jag hugger drönaren uppe på gallret", "attack/hammer/blade", {}),
    ("Jag duckar", "dodge", {}),
    ("Jag väntar", "pass_turn", {}),
    ("Jag går ner i gropen", "move/pit", {}),
    ("Jag drar mig undan till gropen", "withdraw/pit", {}),
    ("Jag går fram till dräkten", "move/pit", {"pit": ("suit",)}),
    ("Jag går till anfall mot drönaren", "attack/hammer/blade", {}),
    ("Jag tar hammaren och slår klingan", "attack/hammer/blade", {}),
    ("Jag slår, jag slår klingan", "attack/hammer/blade", {}),
    ("Jag slår klingan och dräkten", "which target", {}),
    ("Honom slår jag", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("Jag slår av strömmen", "stop", {"pit": ("kestrel",)}),
    ("Jag stänger av dräkten vid konsolen", "stop", {"pit": ("kestrel",)}),
    ("Jag ger mig själv medgel", "gel/inject/ana", {"speaker": "ana", "items": ("gel",)}),
    ("Jag använder sprutan på Kestrel", "gel/inject/kestrel", {"speaker": "ana", "items": ("gel",)}),
    ("Asså jag klipper till dräkten med hammaren", "attack/hammer/suit", {}),
    ("Jag nitar den igen", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("Jag går lös på dräkten", "attack/hammer/suit", {}),
    ("Jag passar på att slå dräkten", "attack/hammer/suit", {}),
    ("Jag skyndar mig ner i gropen", "move/pit", {}),
    ("Jag håller garden uppe", "dodge", {}),
    ("Jag passar", "pass_turn", {}),
])
def test_a_line_names_an_action_and_what_it_holds(line, expected, place):
    assert _read(line, **place) == expected


@pytest.mark.parametrize(("line", "expected", "place"), [
    ("I hit the blade with the hammer", "attack/hammer/blade", {}),
    ("I shoot the suit", "attack/bow/suit", {"speaker": "lina", "items": ("bow",)}),
    ("I give Lina medgel", "gel/inject/lina", {"speaker": "ana", "items": ("hammer", "gel")}),
    ("I hit it again", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("I attack", "which target", {}),
    ("I hit the wounded one", "attack/hammer/blade", {"hp": {"blade": 4}}),
    ("I'm going to attack the drone", "attack/hammer/blade", {}),
    ("I go for the drone", "attack/hammer/blade", {}),
    ("I go back to the pit", "move/pit", {}),
    ("I back away", "withdraw/pit", {}),
    ("I swing at the drone and kill it", "attack/hammer/blade", {}),
    ("I knock the suit out", "subdue/hammer/suit", {}),
    ("I run up to the suit and hit it, but not to kill", "subdue/hammer/suit", {}),
    ("I don't hit the suit", "nothing", {}),
    ("Can I hit the suit", "nothing", {}),
    ("I look around", "nothing", {}),
    ("I hit the blade in the head in one move", "attack/hammer/blade", {}),
    ("I wait this turn", "pass_turn", {}),
    ("I wait for the drone to move", "nothing", {}),
    ("I hit the table", "nothing", {}),
    ("I go mad", "nothing", {}),
    ("I pull the lever", "impossible", {}),
    ("Uh, I'm gonna whack the suit", "attack/hammer/suit", {}),
    ("I keep hitting it", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("I put a bolt in the drone", "attack/bow/blade", {"speaker": "lina", "items": ("bow",)}),
    ("I'm jumping down into the pit", "move/pit", {}),
    ("Imma dodge", "dodge", {}),
    ("I'll sit this one out", "pass_turn", {}),
    ("I hit the suit, if we can reach it", "attack/hammer/suit", {}),
    ("I hit the suit if it moves", "nothing", {}),
])
def test_the_same_holds_in_english(line, expected, place):
    assert _read(line, "en-GB", **place) == expected


@pytest.mark.parametrize("line", [
    "Jag slår dräkten, men inte för att döda",
    "Jag slår dräkten med hammaren utan att döda den",
    "Jag vill inte döda dräkten, jag slår den medvetslös",
    "Jag golvar dräkten",
    "Jag slår dräkten så den tuppar av",
    "Jag slår dräkten. Döda den inte",
    "Jag slår dräkten men jag vill ha den levande",
    "Jag slår dräkten, och slår den medvetslös",
    "Jag slår dräkten men bara så den däckar",
    "Jag slår dräkten så att den somnar",
    "Jag knockar dräkten, döda den inte",
    "Jag vill bara oskadliggöra dräkten",
    "Jag slår dräkten men försöker att inte förstöra den",
    "Jag slår dräkten så vi kan ta den till fånga",
    "Jag slår dräkten men den får inte gå sönder",
    "Jag slår dräkten men undviker att döda den",
    "Jag slår dräkten så den lever",
    "Jag slår dräkten så vi kan förhöra den",
])
def test_a_blow_not_meant_to_kill_never_is(line):
    assert _read(line) == "subdue/hammer/suit"
    # Where the ruleset has no such blow, or the weapon cannot give one, nobody is struck.
    assert _read(line, subdue=False) == "impossible"


@pytest.mark.parametrize("line", [
    "Smash the suit but like not to death", "No killing, I'm going for the suit",
    "I whack the suit just hard enough to drop it, nobody dies", "I hit the suit so it sleeps",
    "I pull my punch and hit the suit",
    "I attack the suit, but I pull the blow so it lives",
    "I hit the suit, I just want it out cold",
    "I hit the suit but I don't want it to die",
    "I hit the suit, let it live",
    "I hit the suit without destroying it",
])
def test_neither_is_one_in_english(line):
    assert _read(line, "en-GB") == "subdue/hammer/suit"


@pytest.mark.parametrize(("line", "locale"), [
    ("Jag slår dräkten, den ska inte överleva", "sv-SE"),
    ("Jag slår dräkten så den inte överlever", "sv-SE"),
    ("Jag vill inte ha den levande, jag slår dräkten", "sv-SE"),
    ("I hit the suit, don't leave it alive", "en-GB"),
    ("Jag slår dräkten, den ska inte däcka", "sv-SE"),
    ("Jag slår dräkten så länge den lever", "sv-SE"),
    ("Jag slår dräkten, ingen nåd", "sv-SE"),
    ("I keep hitting the suit as long as it lives", "en-GB"),
])
def test_a_blow_that_is_to_kill_does(line, locale):
    assert _read(line, locale) == "attack/hammer/suit"


def test_a_bow_does_not_spare_anyone():
    line = "Jag skjuter dräkten, men inte för att döda"
    assert _read(line, items=("bow",)) == "impossible"


@pytest.mark.parametrize("line", [
    "Jag slår inte dräkten", "Ska jag slå dräkten?", "Kan jag slå dräkten",
    "Kan jag gå ner och slå dräkten", "Går jag ner och slår dräkten?",
    "Vad händer om jag går fram och slår dräkten", "Jag springer inte fram och slår dräkten",
    "Lina slår dräkten", "Lina springer fram och slår dräkten", "Hon slår dräkten",
    "Hej på dig", "Dräkten", "Jag ropar åt dräkten att lägga av", "Jag går bärsärk",
    "Jag slår näven i bordet", "Jag sticker härifrån", "",
    # What somebody else does, or is told to do.
    "Jag tycker att Lina ska slå dräkten", "Jag ber Lina slå dräkten", "Du slår väl dräkten",
    "Då springer du ner i gropen", "Dräkten slår Lina", "Slå dräkten, Lina", "Lina, slå dräkten",
    # What is only thought of, or was done.
    "Jag borde slå dräkten", "Jag kan slå dräkten", "Går det att slå dräkten",
    "Jag låtsas slå dräkten", "Jag slog dräkten",
    # What only happens if something else does, or later.
    "Om den rör sig slår jag dräkten", "Jag slår dräkten om den rör sig",
    "Jag slår dräkten när den kommer hit", "Jag slår dräkten nästa runda",
    "Jag slår dräkten eller duckar",
    # What only sounds like it.
    "Det går bra", "Så fort jag kan", "Jag slår vad om att dräkten är trasig",
    "Det känns som jag slår dräkten", "Jag tänker på att slå dräkten",
    # What is asked after it is said, what was, and what only tells where something is.
    "Jag vill slå dräkten men går det ens", "Jag slår dräkten, går det?",
    "Förra gången jag slår dräkten", "Spaken är där va", "Jag går på den flygande grejen",
    "Jag smäller upp dörren", "Jag krossar rutan",
    "Snart slår jag dräkten", "Jag undviker att slå dräkten", "Slå den Lina", "Slå den, Lina",
    "Hammaren biter inte på dräkten", "Dräkten tar hammaren", "Hammaren på dräkten?",
    "Kestrel är trött", "Kestrel kan slå dräkten",
    "Jag förstör stämningen", "Det passar bra",
])
def test_what_is_no_declaration_of_the_speakers_is_none(line):
    assert _read(line, memory=ON_BLADE) == "nothing"


@pytest.mark.parametrize("line", [
    "I think Lina should hit the suit", "Lina, hit the suit", "It hits me", "I'm hit",
    "You go down into the pit", "Can I hit the suit", "Maybe I hit the suit",
    "If it moves I hit the suit", "I hit the suit if it moves", "I hit the suit next turn",
    "I hit the suit or I dodge", "I pretend to hit the suit", "Here we go", "Way to go",
    "Last time I hit the drone it went horribly", "Ow that thing just cut me", "Go Lina",
    "I hold off on hitting the suit", "I think about hitting the suit",
    "It looks like I hit the suit", "The suit is swinging at me", "I slam the door",
    "I take that back", "I cut myself", "I'll hit the suit later", "I hit it a minute ago",
    "I pass the dice", "Hit it Lina", "Kestrel hit the suit", "Kestrel's hit the suit",
    "Kestrel is tired", "My hammer is on the suit", "Hammer on the suit?", "I've got your back",
])
def test_what_is_no_declaration_in_english(line):
    assert _read(line, "en-GB", memory=ON_BLADE) == "nothing"


@pytest.mark.parametrize(("line", "expected", "place"), [
    ("Honom slår jag", "attack/hammer/blade", {"memory": ON_BLADE}),
    ("Lina, jag slår dräkten", "attack/hammer/suit", {}),
    ("Dräkten, slå den", "attack/hammer/suit", {}),
    ("Jag ger Lina medgel så hon kan slå dräkten", "gel/inject/lina", WITH_GEL),
    ("Jag går ner i gropen medan Lina skjuter klingan", "move/pit", {}),
    ("Jag går ner i gropen och nästa runda slår jag dräkten", "move/pit", {}),
    ("Istället för att slå dräkten duckar jag", "dodge", {}),
    # What comes after the wait is what they do, so the words alone do not settle it.
    ("Jag väntar tills Lina slår dräkten", "nothing", {}),
    ("Jag väntar tills dräkten vänder sig bort, då springer jag ner i gropen", "move/pit", {}),
    ("Jag väntar till nästa runda", "pass_turn", {}),
    ("Jag gör ingenting", "pass_turn", {}),
])
def test_what_the_speaker_does_is_told_from_what_stands_beside_it(line, expected, place):
    assert _read(line, **place) == expected


@pytest.mark.parametrize(("line", "expected"), [
    ("Jag slår klingan, nej, dräkten", "attack/hammer/suit"),
    ("Jag slår klingan. Nej, jag duckar", "dodge"),
    ("Jag slår klingan, nej, jag slår dräkten", "attack/hammer/suit"),
    ("Jag slår klingan, inte dräkten", "attack/hammer/blade"),
    ("Jag slår dräkten eller klingan", "which target"),
])
def test_a_line_that_changes_its_mind_means_the_last_it_says(line, expected):
    assert _read(line) == expected


@pytest.mark.parametrize(("line", "locale", "expected", "place"), [
    ("Kestrel slår dräkten", "sv-SE", "attack/hammer/suit", {}),
    ("Ana ger Lina medgel", "sv-SE", "gel/inject/lina", WITH_GEL),
    ("Ana ger sig själv medgel", "sv-SE", "gel/inject/ana", WITH_GEL),
    ("Kestrel goes for the suit", "en-GB", "attack/hammer/suit", {}),
    ("Kestrel dodges", "en-GB", "dodge", {}),
    ("Ana uses the injector on Lina", "en-GB", "gel/inject/lina", WITH_GEL),
])
def test_ones_own_character_by_name_is_oneself(line, locale, expected, place):
    assert _read(line, locale, **place) == expected


@pytest.mark.parametrize(("line", "locale"), [
    ("Hammaren på dräkten, tack", "sv-SE"), ("Pang på dräkten", "sv-SE"),
    ("Hammer to the suit", "en-GB"), ("The hammer on the suit please", "en-GB"),
])
def test_a_weapon_aimed_at_somebody_needs_no_verb(line, locale):
    assert _read(line, locale) == "attack/hammer/suit"


@pytest.mark.parametrize(("line", "locale", "said", "rest"), [
    # A word of another action, or what is done to somebody the next thing is not aimed at.
    ("Jag stänger dörren och slår klingan", "sv-SE", "Jag stänger dörren", "slår klingan"),
    ("Jag botar Kestrel och sen slår jag klingan", "sv-SE", "Jag botar Kestrel",
     "slår jag klingan"),
    ("I bandage Lina and then I hit the drone", "en-GB", "I bandage Lina", "I hit the drone"),
    ("I bandage Lina and dodge", "en-GB", "I bandage Lina", "dodge"),
    ("Ner i gropen och sen slår jag klingan", "sv-SE", "Ner i gropen", "slår jag klingan"),
])
def test_what_follows_something_untold_is_not_done_in_its_place(line, locale, said, rest):
    found = read(line, _fight(locale, "ana"), _words(locale), Memory())
    assert (found.outcome, found.said, found.rest) == (Outcome.NOTHING, said, rest)


@pytest.mark.parametrize("line", [
    "Jag lyfter hammaren och slår dräkten", "Jag tar ett djupt andetag och slår dräkten",
    "Jag siktar på dräkten och slår", "Jag litar på dig Lina, jag slår dräkten",
])
def test_what_only_leads_up_to_a_blow_does_not_stop_it(line):
    assert _read(line) == "attack/hammer/suit"


@pytest.mark.parametrize(("line", "locale", "expected"), [
    ("Jag backar och går upp på gallret", "sv-SE", "withdraw/gangway"),
    ("Jag drar mig ur striden och springer upp", "sv-SE", "withdraw/gangway"),
    ("Back off and move up to the walkway", "en-GB", "withdraw/gangway"),
])
def test_one_way_told_in_two_steps_is_walked_once(line, locale, expected):
    found = read(line, _fight(locale, **IN_THE_PIT), _words(locale), Memory())
    assert (found.option, found.rest) == (expected, "")


def test_two_ways_are_two():
    found = read("Jag springer ner i gropen och går upp på gallret", _fight(), _words(), Memory())
    assert (found.option, found.rest) == ("move/pit", "går upp på gallret")


def test_a_place_called_down_is_one_only_for_who_goes_there():
    # The game calls the pit "down" and the walkway "up".
    names = {"pit": ("gropen", "ner"), "gangway": ("gallret", "upp")}

    def found(line: str, **place) -> str:
        fight = _fight(**place)
        fight = replace(fight, things=tuple(
            replace(one, names=names.get(one.id, one.names)) for one in fight.things))
        return read(line, fight, _words(), Memory()).option

    assert found("Jag går ner") == "move/pit" and found("Jag går upp") == "move/gangway"
    assert found("Jag skjuter ner klingan", items=("bow",), pit=("suit",)) == "attack/bow/blade"


def test_whoever_one_walked_up_to_is_who_one_hits_next():
    assert _read("Jag springer fram till dräkten och slår") == "attack/hammer/suit"
    assert _read("Jag slår", memory=Memory(near="suit")) == "attack/hammer/suit"
    # It says no more than that one stands beside them.
    assert _read("Jag slår den andra", memory=Memory(near="suit")) == "which target"
    assert _read("Jag slår bordet", memory=Memory(near="suit")) == "nothing"
    memory, fight = Memory(near="suit"), _fight()
    memory.keep(fight, fight.option("dodge"))
    assert memory.near == ""


def test_the_rest_of_a_line_is_the_speakers_without_saying_so():
    fight, words = _fight("en-GB", "ana", items=("hammer", "gel")), _words("en-GB")
    found = read("I run down to the pit and give Lina the medgel", fight, words, Memory())
    assert (found.option, found.rest) == ("move/pit", "give Lina the medgel")
    assert read(found.rest, fight, words, Memory(rest=found.rest)).option == "gel/inject/lina"
    # Said on its own it may as well be an order to somebody else.
    assert read(found.rest, fight, words, Memory()).outcome == Outcome.NOTHING


def test_the_words_of_one_deed_can_be_from_two_of_its_lines():
    assert _read("Jag stänger av strömmen", pit=("kestrel",)) == "stop"
    assert _read("Jag stänger av klingan", pit=("kestrel",)) == "nothing"


def test_the_other_one_is_not_whom_one_last_aimed_at():
    assert _read("Jag slår den andra", memory=ON_BLADE) == "attack/hammer/suit"
    assert _read("Jag slår den andra") == "which target"


@pytest.mark.parametrize(("line", "locale", "option"), [
    ("Skönt, Lina är vaken! Jag slår den med hammaren igen.", "sv-SE", "attack/hammer/suit"),
    ("Lina reser sig. Jag slår till den igen.", "sv-SE", "attack/hammer/suit"),
    ("Good, Lina is awake! I hit it again.", "en-GB", "attack/hammer/suit"),
    # Who can be hit, and what the speaker does themselves, still belongs to what follows.
    ("Klingan! Jag slår den med hammaren.", "sv-SE", "attack/hammer/blade"),
    ("Jag siktar på Lina. Jag slår.", "sv-SE", ""),
])
def test_a_sentence_that_only_tells_of_a_friend_does_not_stop_the_next(line, locale, option):
    fight, memory = _fight(locale), Memory()
    memory.keep(fight, fight.option("attack/hammer/suit"))
    found = read(line, fight, _words(locale), memory)
    assert found.option == option if option else found.outcome == Outcome.IMPOSSIBLE


def test_a_way_from_somebody_is_not_a_way_to_them():
    assert _read("Jag springer ifrån dräkten", **IN_THE_PIT) == "move/gangway"
    assert _read("Jag backar från dräkten", **IN_THE_PIT) == "withdraw/gangway"
    assert _read("I back away from the suit", "en-GB", **IN_THE_PIT) == "withdraw/gangway"


@pytest.mark.parametrize("line", ["Jag slår dräkten, okej?", "Jag slår dräkten. Kan jag backa sen?",
                                  "Hallå, vad är det där, jag slår dräkten"])
def test_a_question_beside_a_declaration_does_not_undo_it(line):
    assert _read(line) == "attack/hammer/suit"


@pytest.mark.parametrize(("line", "place"), [
    ("Jag drar i spaken", {}),  # it stands in the pit
    ("Jag slår Lina", {}),  # one of their own
    ("Jag skjuter dräkten", {}),  # not with a hammer
])
def test_what_cannot_be_chosen_never_becomes_something_else(line, place):
    assert read(line, _fight(**place), _words(), Memory()).outcome == IMPOSSIBLE.outcome


@pytest.mark.parametrize("line", [
    "Jag slår dräkten med armborstet",  # not carried
    "Jag slår dräkten med yxan",  # there is none
    "Jag slår dräkten med näven"])
def test_a_tool_one_does_not_have_is_left_to_the_narrator(line):
    # "That cannot be done now" would be no answer to it.
    assert read(line, _fight(), _words(), Memory()).outcome == Outcome.NOTHING


def test_a_choice_that_is_barred_is_taken_with_its_reason():
    fight = _fight()
    found = read("Jag går till gångbanan", fight, _words(), Memory())
    assert fight.option(found.option).reason == "already_there"


@pytest.mark.parametrize(("line", "first", "said", "rest"), [
    ("Jag springer ner i gropen och slår på nödstoppet", "move/pit",
     "Jag springer ner i gropen", "slår på nödstoppet"),
    ("Jag slår klingan, sen springer jag ner i gropen", "attack/hammer/blade",
     "Jag slår klingan", "springer jag ner i gropen"),
    ("Jag springer fram till dräkten och slår den, men inte för att döda", "move/pit",
     "Jag springer fram till dräkten", "slår den, men inte för att döda"),
    ("Utan att döda springer jag fram till dräkten och slår den", "move/pit",
     "Utan att döda springer jag fram till dräkten", "Utan att döda, slår den"),
    ("Jag rusar ner hugger dräkten", "move/pit", "Jag rusar ner", "hugger dräkten"),
    ("Jag går ner, slår på nödstoppet och duckar", "move/pit",
     "Jag går ner", "slår på nödstoppet och duckar"),
])
def test_a_line_that_says_two_things_is_parted(line, first, said, rest):
    found = read(line, _fight(pit=("suit",)), _words(), Memory())
    assert (found.option, found.said, found.rest) == (first, said, rest)


def test_what_the_speaker_does_beside_somebody_else_is_theirs():
    assert _read("Lina slår dräkten så jag backar") == "withdraw/pit"
    assert _read("Lina slår dräkten, jag duckar") == "dodge"


def test_whom_a_line_walks_to_is_who_the_rest_of_it_means():
    words, memory = _words(), Memory()
    before = _fight(pit=("suit",))
    found = read("Jag springer fram till dräkten och slår den", before, words, memory)
    memory.keep(before, before.option(found.option), found.target)
    assert memory == Memory("suit", "", near="suit")
    there = _fight(pit=("suit", "blade", "kestrel"))
    assert read(found.rest, there, words, memory).option == "attack/hammer/suit"


def test_walking_to_someone_who_stands_here_is_left_out():
    found = read("Jag springer fram till klingan och slår den", _fight(), _words(), Memory())
    assert (found.option, found.rest) == ("attack/hammer/blade", "")


def test_a_way_nobody_names_is_the_only_one_when_the_rest_cannot_be_done_here():
    line = "Jag springer fram och drar i spaken"
    found = read(line, _fight(), _words(), Memory())
    assert (found.option, found.rest) == ("move/pit", "drar i spaken")
    there = read(line, _fight(pit=("kestrel",)), _words(), Memory())
    assert (there.option, there.rest) == ("stop", "")


def test_a_way_nobody_names_is_kept_when_the_rest_can_be_done_anywhere():
    found = read("Jag hoppar ner och sen duckar jag", _fight(), _words(), Memory())
    assert (found.option, found.rest) == ("move/pit", "duckar jag")


@pytest.mark.parametrize(("line", "locale", "expected"), [
    ("Hammaren nu! Jag slår klingan.", "sv-SE", "attack/hammer/blade"),
    ("Då slår jag med hammaren igen, det gick ju bra på dräkten. Jag slår klingan, så den ramlar.",
     "sv-SE", "attack/hammer/blade"),
    ("Jag slår igen! Jag slår klingan med hammaren.", "sv-SE", "attack/hammer/blade"),
    ("The hammer now! I hit the drone.", "en-GB", "attack/hammer/blade"),
    ("I hit with the hammer again, it went well on the suit. I hit the drone.", "en-GB",
     "attack/hammer/blade"),
    # What it is done with stands in the last of them, and so does that it is not to kill.
    ("Jag slår med hammaren. Jag skjuter klingan med armborstet.", "sv-SE", "attack/bow/blade"),
    ("Jag slår med hammaren, men döda inte! Jag slår klingan.", "sv-SE", "subdue/hammer/blade"),
])
def test_a_blow_told_twice_is_dealt_to_the_one_who_is_named(line, locale, expected):
    fight = _fight(locale, items=("hammer", "bow"))
    found = read(line, fight, _words(locale), Memory("suit"))
    assert (found.option, found.rest) == (expected, "")


@pytest.mark.parametrize("line", [
    "Jag slår dräkten. Jag slår klingan.",
    "Jag slår dräkten och sen slår jag klingan.",
])
def test_two_who_are_named_are_two_blows(line):
    found = read(line, _fight(), _words(), Memory())
    assert found.option == "attack/hammer/suit" and "klingan" in found.rest


@pytest.mark.parametrize(("line", "locale"), [
    ("Dräkten, du är inte klok! Jag slår klingan.", "sv-SE"),
    ("Dräkten är farlig! Jag slår klingan.", "sv-SE"),
    ("The suit is mad! I hit the drone.", "en-GB"),
    ("Jag ser dräkten där borta! Jag slår klingan.", "sv-SE"),
])
def test_a_sentence_about_another_is_not_about_whom_the_next_one_aims_at(line, locale):
    assert _read(line, locale) == "attack/hammer/blade"


@pytest.mark.parametrize(("line", "locale"), [
    ("Lugn, Lina, slå dräkten!", "sv-SE"),
    ("Snyggt! Lina, slå dräkten nu!", "sv-SE"),
    ("Easy, Lina, hit the suit!", "en-GB"),
])
def test_what_a_comrade_is_told_to_do_is_not_done(line, locale):
    assert _read(line, locale) == Outcome.NOTHING.value


def test_what_an_opponent_is_told_to_do_is_not_done():
    line = "Klingan, jag lovar att det ordnar sig. Gå bort från dräkten bara."
    assert _read(line) == Outcome.IMPOSSIBLE.value


def test_a_verb_goes_before_what_the_next_sentence_hints_at():
    lever = Known("lever", without_slots(("Dra i spaken", "jag drar i den röda spaken")), ("drar i",))
    fight, words = _fight(), _words()
    fight = replace(fight, actions=(*fight.actions, lever),
                    options=(*fight.options, Option("lever", "lever", {})))
    line = "Jag slår till dräkten. Din röda spaken kan du ha!"
    assert read(line, fight, words, Memory()).option == "attack/hammer/suit"


@pytest.mark.parametrize(("line", "locale"), [
    ("Jag slår till! Klingan, du behöver inte göra det här!", "sv-SE"),
    ("Jag slår till. Klingan! Du behöver inte göra det här.", "sv-SE"),
    ("I strike! Drone, you don't have to do this!", "en-GB"),
])
def test_somebody_who_is_spoken_to_afterwards_is_no_target(line, locale):
    assert read(line, _fight(locale), _words(locale), Memory()).outcome == Outcome.ASK


@pytest.mark.parametrize("line", ["Över min döda kropp! Klingan, lyssna på mig!",
                                  "Vi är alla döda om du fortsätter, klingan!"])
def test_the_dead_are_no_blow(line):
    assert _read(line) == Outcome.NOTHING.value


@pytest.mark.parametrize(("line", "expected"), [
    ("Nu slår jag till dräkten", "attack/hammer/suit"),
    ("Då går jag loss på klingan", "attack/hammer/blade"),
    ("Då går jag närmare konsolen", "move/pit"),
    ("Nu går jag loss på klingan, och sen duckar jag", "attack/hammer/blade"),
])
def test_who_does_it_can_stand_inside_the_verb(line, expected):
    assert _read(line) == expected


def _gendered(**pronouns: str) -> Fight:
    """The encounter where some have words such as "her" of their own."""
    fight = _fight()
    return replace(fight, things=tuple(
        replace(one, pronouns=frozenset(pronouns.get(one.id, "").split())) for one in fight.things))


@pytest.mark.parametrize(("line", "target", "expected"), [
    ("Jag slår henne", "", "attack/hammer/suit"),
    ("Jag slår henne", "blade", "attack/hammer/suit"),
    ("Jag slår honom igen", "suit", "attack/hammer/blade"),
    ("Jag slår henne innan hon hinner undan", "blade", "attack/hammer/suit"),
    # The first of such words after the verb is the one who is hit.
    ("Jag slår till så han släpper henne", "suit", "attack/hammer/blade"),
    ("Jag slår till så att hon tappar den", "blade", "attack/hammer/suit"),
    # Nobody is "it" here.
    ("Jag slår på det hon har i bältet", "blade", "attack/hammer/suit"),
    # Nobody has this one, so it means whom it did before.
    ("Jag slår den", "blade", "attack/hammer/blade"),
])
def test_her_is_never_somebody_with_other_words(line, target, expected):
    fight = _gendered(suit="hon henne", blade="han honom")
    assert read(line, fight, _words(), Memory(target)).option == expected


def test_her_goes_before_one_without_words_and_two_of_them_are_asked_about():
    words = _words()
    assert read("Jag slår henne", _gendered(suit="hon henne"), words, Memory("blade")).option \
        == "attack/hammer/suit"
    both = _gendered(suit="hon henne", blade="hon henne")
    assert read("Jag slår henne", both, words, Memory()).outcome == Outcome.ASK
    assert read("Jag slår henne", both, words, Memory("blade")).option == "attack/hammer/blade"


def test_her_answers_a_question_and_says_who_sets_off_an_order():
    words, fight = _words(), _gendered(suit="hon henne", blade="han honom")
    asked = read("Jag anfaller", fight, words, Memory())
    assert answer("henne", fight, words, Memory("blade"), asked).option == "attack/hammer/suit"
    assert answer("honom", fight, words, Memory(), asked).option == "attack/hammer/blade"
    waits = _with_orders(fight)
    for line, met in (("Om hon ger sig av slår jag henne", "suit"),
                      ("Om han ger sig av slår jag honom", "blade")):
        found = read(line, waits, words, Memory("blade" if met == "suit" else "suit"))
        assert found.option.endswith(f"/{met}")


def test_an_answer_that_goes_on_to_say_what_is_done_is_a_line_of_its_own():
    net = Known("net", without_slots(("Fånga {{ slot.target }} med nätet",
                                      "jag kastar nätet på {{ slot.target }}")),
                ("kastar nätet",), {"target": ACTOR})
    fight, words = _fight(), _words()
    fight = replace(fight, actions=(*fight.actions, net), options=(*fight.options, *(
        Option(f"net/{foe}", "net", {"target": foe}) for foe in FOES)))
    asked = read("Jag anfaller", fight, words, Memory())
    line = "Klingan! Jag kastar nätet på den nu."
    assert answer(line, fight, words, Memory(), asked) is None
    assert read(line, fight, words, Memory()).option == "net/blade"
    # What comes after it, or is aimed at the other one, waits its turn.
    for line, rest in (("Klingan, och sen kastar jag nätet på den", "kastar jag nätet på den"),
                       ("Klingan. Jag kastar nätet på dräkten", "Jag kastar nätet på dräkten"),
                       ("Klingan. Jag duckar", "Jag duckar")):
        found = answer(line, fight, words, Memory(), asked)
        assert (found.option, found.rest) == ("attack/hammer/blade", rest)


def test_a_question_is_answered_with_what_tells_them_apart():
    fight, words, memory = _fight(), _words(), Memory()
    asked = read("Jag anfaller, sen springer jag ner", fight, words, memory)
    assert (asked.outcome, asked.slot, len(asked.among)) == (Outcome.ASK, "target", 2)
    for line in ("klingan", "den med klingan", "Drönaren!", "jag slår drönaren"):
        found = answer(line, fight, words, memory, asked)
        assert (found.option, found.rest) == ("attack/hammer/blade", "springer jag ner")
    # Another declaration is no answer, nor is what names neither or somebody else.
    for line in ("jag duckar", "vad sa du", "Lina"):
        assert answer(line, fight, words, memory, asked) is None


@pytest.mark.parametrize(("line", "expected"), [
    ("nej, klingan", "attack/hammer/blade"),
    ("inte dräkten", "attack/hammer/blade"),
    ("klingan, inte dräkten", "attack/hammer/blade"),
    ("ta klingan", "attack/hammer/blade"),
    ("klingan, men inte för att döda", "subdue/hammer/blade"),
    ("klingan, och slå den medvetslös", "subdue/hammer/blade"),
    ("klingan så den däckar", "subdue/hammer/blade"),
    ("klingan men den ska inte däcka", "attack/hammer/blade"),
    ("klingan, hon är farligast", "attack/hammer/blade"),
    # What asks something back, or tells of another, is no answer.
    ("Vilken är mest skadad?", None),
    ("hur mår klingan", None),
    ("är klingan farlig", None),
    ("Lina tar klingan", None),
    ("nej, hon tar klingan", None),
    ("den som slog Lina", None),
    ("båda", None),
    ("nej", None),
])
def test_an_answer_says_which_and_can_say_how(line, expected):
    fight, words = _fight(), _words()
    asked = read("Jag anfaller", fight, words, Memory())
    found = answer(line, fight, words, Memory(), asked)
    assert (found and found.option) == expected


def test_an_answer_can_go_on_with_something_else():
    fight, words = _fight(), _words()
    asked = read("Jag anfaller", fight, words, Memory())
    found = answer("Klingan, och sen duckar jag", fight, words, Memory(), asked)
    assert (found.option, found.rest) == ("attack/hammer/blade", "duckar jag")


def test_an_answer_does_not_spare_anyone_a_weapon_cannot():
    fight, words = _fight(items=("bow",)), _words()
    asked = read("Jag anfaller", fight, words, Memory())
    found = answer("klingan, utan att döda den", fight, words, Memory(), asked)
    assert found.outcome == Outcome.IMPOSSIBLE


def test_more_than_one_thing_can_be_asked_for():
    fight, words = _fight(items=("hammer", "bow")), _words()
    asked = read("Jag anfaller", fight, words, Memory())
    then = answer("dräkten", fight, words, Memory(), asked)
    assert (then.outcome, then.slot) == (Outcome.ASK, "weapon")
    assert answer("hammaren", fight, words, Memory(), then).option == "attack/hammer/suit"
    # What was used last is used again.
    found = read("Jag slår dräkten", fight, words, Memory(item="bow"))
    assert found.option == "attack/bow/suit"


def test_two_actions_that_fit_as_well_are_asked_about():
    fight = _fight(speaker="ana", items=("gel",))
    drink = Known("gel/drink", ("Drick medgel",), fight.actions[-2].verbs, item="gel")
    both = replace(fight, actions=(*fight.actions, drink),
                   options=(*fight.options, Option("gel/drink", "gel/drink", {})))
    asked = read("Jag använder sprutan", both, _words(), Memory())
    assert (asked.outcome, asked.slot) == (Outcome.ASK, "")
    assert answer("jag dricker det", both, _words(), Memory(), asked).option == "gel/drink"


@pytest.mark.parametrize("line", ["Jag slår, men inte för att döda",
                                  "Jag anfaller utan att döda"])
def test_a_blow_that_spares_whoever_it_hits_is_asked_about(line):
    assert _read(line) == "which target"


@pytest.mark.parametrize(("line", "expected"), [
    ("Jag knuffar Lina mot dräkten", "push/suit/lina"),
    ("Jag knuffar dräkten mot klingan", "push/blade/suit"),
    ("Jag knuffar dräkten", "which onto"),
    ("Jag knuffar", "which who"),
])
def test_two_of_a_kind_are_named_in_the_order_the_action_is_worded(line, expected):
    fight, everyone = _fight(), (*PARTY[1:], *FOES)
    # The rules may well list them the other way round.
    push = Known("push", ("jag knuffar mot",), ("knuffar",), {"onto": ACTOR, "who": ACTOR},
                 label="Knuffa <who> mot <onto>")
    fight = replace(fight, actions=(*fight.actions, push), options=(*fight.options, *(
        Option(f"push/{onto}/{who}", "push", {"onto": onto, "who": who})
        for onto in everyone for who in everyone if onto != who)))
    found = read(line, fight, _words(), Memory())
    assert (found.option or f"which {found.slot}") == expected


@pytest.mark.parametrize(("line", "other"), [
    ("Jag slår dräkten med hammaren!", ""),
    ("Jag slår dräkten så hårt jag kan", ""),
    ("Jag slår den skadade dräkten med hammaren", ""),
    ("Jag slår dräkten, men bara lite löst", "subdue/hammer/suit"),
    ("Jag skjuter dräkten, men bara lite löst", ""),  # nothing gentler is done with a bow
    ("Jag slår dräkten utan att döda den, men bara lite löst", ""),
    ("Jag går upp på gångbanan, men bara lite löst", ""),
])
def test_words_that_could_mean_the_gentler_blow_are_pointed_out(line, other):
    hero = "lina" if "skjuter" in line else "kestrel"
    fight = _fight(speaker=hero, items=("bow",) if hero == "lina" else ("hammer",),
                   pit=(hero, "suit"))
    found = read(line, fight, _words(), Memory())
    assert found.outcome == Outcome.TAKEN and found.other == other


@pytest.mark.parametrize(("line", "option"), [
    ("Jag ger Kestrel medgel så det slutar göra ont!", "gel/inject/kestrel"),
    ("Jag vill tillbaka till gångbanan, det är läskigt här", "move/gangway"),
    ("Jag skulle vilja slå dräkten, om det går", "attack/hammer/suit"),
    ("Jag går upp på gångbanan och kollar läget, om man kan trycka på nödstoppet", "move/gangway"),
    ("Vi går upp på gångbanan om dräkten rör sig", ""),
    ("Någon gång ska jag gå upp på gångbanan, men inte idag", ""),
    ("Jag botar mig själv och sen springer jag upp på gångbanan", ""),
])
def test_what_is_added_to_a_declaration_does_not_hide_it(line, option):
    fight = _fight(speaker="ana", items=("hammer", "gel"), pit=("ana", "suit"), hp={"kestrel": 3})
    assert read(line, fight, _words(), Memory()).option == option


def test_an_answer_with_a_part_for_each_slot_goes_through_the_same_checks():
    fight, words = _fight(), _words()

    def settled(line: str, action: str, memory: Memory | None = None, **held: str):
        return settle(line, action, held, fight, words, memory or Memory())

    line = "nu ska dräkten få smaka på stål"
    assert settled(line, "attack", target="suit").option == "attack/hammer/suit"
    assert settled(line, "attack").slot == "target"
    assert settled(line, "attack", target="lina") == IMPOSSIBLE
    assert settled(line, "sing") == NOTHING
    # What the line says for itself still counts.
    assert settled("dräkten ska få, men inte dö, inte döda den", "attack",
                   target="suit").option == "subdue/hammer/suit"
    assert settled("nu ska dräkten få så den däckar", "attack",
                   target="suit").option == "subdue/hammer/suit"
    assert settled("nu ska den få", "attack", ON_BLADE).option == "attack/hammer/blade"


REFUSED = "no_order"
ORDERS = {
    "sv-SE": [
        ("Om drönaren går slår jag den", "order/attack/hammer/blade", ""),
        ("Om dräkten sticker så slår jag till med hammaren", "order/attack/hammer/suit", ""),
        ("Jag slår dräkten om den springer", "order/attack/hammer/suit", ""),
        ("Så fort dräkten går hugger jag", "order/attack/hammer/suit", ""),
        ("Om drönaren går, slå den!", "order/attack/hammer/blade", ""),
        ("Jag är beredd att slå om dräkten går", "order/attack/hammer/suit", ""),
        ("Jag håller ett öga på dräkten och slår om den går", "order/attack/hammer/suit", ""),
        ("Om dräkten försöker smita, slår jag ner den utan att döda",
         "order/subdue/hammer/suit", ""),
        # Whoever it is.
        ("Den som går härifrån slår jag", "order/attack/hammer", ""),
        ("Slå den första som springer", "order/attack/hammer", ""),
        ("Om nån av dom drar så smäller jag till", "order/attack/hammer", ""),
        ("Om han går slår jag honom", "which target", ""),
        # What is done now, beside it.
        ("Jag slår dräkten, och om den går slår jag igen", "order/attack/hammer/suit",
         "Jag slår dräkten"),
        ("Jag går upp på gångbanan och om någon går slår jag", "order/attack/hammer",
         "Jag går upp på gångbanan"),
        # Nothing there is an order for, and a blow then is none now.
        ("Om dräkten går slår jag drönaren", REFUSED, ""),
        ("Om Lina går slår jag henne", REFUSED, ""),
        ("Om dräkten hostar slår jag den", REFUSED, ""),
        ("Om dräkten inte går slår jag den", REFUSED, ""),
        # No condition, or nothing that is done on one.
        ("Jag vänder mig om och slår dräkten", "nothing", ""),
        ("Jag går upp på gångbanan så fort jag kan", "move/gangway", ""),
        ("Kan jag slå den om den går?", "nothing", ""),
        ("Vad händer om jag går upp?", "nothing", ""),
        ("Jag är redo att slå dräkten", "nothing", ""),
    ],
    "en-GB": [
        ("If the drone leaves I hit it", "order/attack/hammer/blade", ""),
        ("If the suit runs, I hit it with the hammer", "order/attack/hammer/suit", ""),
        ("I hit the suit if it runs", "order/attack/hammer/suit", ""),
        ("As soon as the suit moves I hit it", "order/attack/hammer/suit", ""),
        ("If the drone leaves, hit it!", "order/attack/hammer/blade", ""),
        ("I'm ready to hit it if the suit leaves", "order/attack/hammer/suit", ""),
        ("If the suit tries to get away I knock it out without killing it",
         "order/subdue/hammer/suit", ""),
        ("Whoever leaves gets hit", "order/attack/hammer", ""),
        ("I strike if anyone leaves", "order/attack/hammer", ""),
        ("If it leaves I hit it", "which target", ""),
        ("I hit the suit, and if it leaves I hit it again", "order/attack/hammer/suit",
         "I hit the suit"),
        ("I dodge. If the drone goes, I hit it", "order/attack/hammer/blade", "I dodge."),
        ("If the suit leaves I hit the drone", REFUSED, ""),
        ("If the suit coughs I hit it", REFUSED, ""),
        ("If the suit doesn't leave I hit it", REFUSED, ""),
        ("I turn round and hit the suit", "attack/hammer/suit", ""),
        ("I go up on the walkway as fast as I can", "move/gangway", ""),
        ("Can I hit it if it leaves?", "nothing", ""),
        ("I am ready to hit the suit", "nothing", ""),
    ],
}


@pytest.mark.parametrize(("locale", "line", "expected", "rest"), [
    (locale, *row) for locale, rows in ORDERS.items() for row in rows])
def test_what_is_said_of_a_moment_to_come_is_an_order_and_never_done_now(
        locale, line, expected, rest):
    found = read(line, _with_orders(_fight(locale), locale), _words(locale), Memory())
    said = f"which {found.slot or 'action'}" if found.outcome == Outcome.ASK \
        else found.option or found.outcome.value
    assert (said, found.rest) == (expected, rest)


def test_he_in_an_order_is_the_one_last_aimed_at_and_an_answer_picks_the_order():
    fight, words = _with_orders(_fight()), _words()
    line = "Om han går slår jag honom"
    assert read(line, fight, words, ON_BLADE).option == "order/attack/hammer/blade"
    asked = read(line, fight, words, Memory())
    assert answer("dräkten", fight.about(asked.among), words, Memory(), asked).option == "order/attack/hammer/suit"


@pytest.mark.parametrize(("locale", "line"), [
    ("sv-SE", "Jag slår klingan med hammaren"), ("sv-SE", "Jag slår klingan och springer ner i gropen"),
    ("sv-SE", "Jag springer ner i gropen"), ("sv-SE", "Vad gör dräkten?"), ("sv-SE", "Jag anfaller"),
    ("en-GB", "I hit the drone with the hammer"), ("en-GB", "I run down into the pit"),
    ("en-GB", "I hit the suit but I don't want to kill it")])
def test_a_line_without_a_condition_is_read_as_where_nothing_can_be_ordered(locale, line):
    fight, words = _fight(locale), _words(locale)
    assert read(line, _with_orders(fight, locale), words, Memory()) \
        == read(line, fight, words, Memory())


def test_a_long_line_is_read_in_no_time():
    fight, words = _fight(items=("hammer", "bow", "gel"), pit=("suit",)), _words()
    line = "Jag springer fram till dräkten och slår den med hammaren, men inte för att döda"
    read(line, fight, words, Memory())
    best = min(_timed(line, fight, words) for _ in range(20))
    # A busy machine takes several times as long as one at rest, and the wait is still not heard.
    assert best < 0.050


def test_a_heavy_pack_does_not_slow_it_down():
    light, words = _fight(items=("hammer", "bow", "gel"), pit=("suit",)), _words()
    more = [f"thing_{at}" for at in range(40)]
    heavy = replace(
        light, things=(*light.things, *(Thing(one, ITEM, (f"sak nummer {one}",)) for one in more)),
        options=(*light.options, *(Option(f"attack/{one}/{foe}", "attack", {
            "weapon": one, "target": foe}) for one in more for foe in FOES)))
    line = "Jag springer fram till dräkten och slår den med hammaren, men inte för att döda"
    # Taken in turns, so that a busy machine slows both down; it is about 1.5 times as long.
    took = [(_timed(line, light, words), _timed(line, heavy, words)) for _ in range(20)]
    assert min(one for _, one in took) < 3 * min(one for one, _ in took)


def _timed(line: str, fight: Fight, words: Words) -> float:
    began = time.perf_counter()
    read(line, fight, words, Memory())
    return time.perf_counter() - began
