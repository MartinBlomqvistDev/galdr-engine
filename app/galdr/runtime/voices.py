"""The voices and the languages a game is spoken with.

A game's ``voices.yaml`` gives each voice settings of its own and a ``bind``
with its name at each speech provider. A voice without a binding would be
read by the synthesizer's own narrator, who may speak another language, so
``galdr validate --profile`` stops it before anybody has to hear it.
"""

from __future__ import annotations

from galdr.pkg.compiler import CompiledPackage
from galdr.pkg.game import Game
from galdr.pkg.lang import load_lang
from galdr.pkg.loader import PackageIssue
from galdr.pkg.schemas import Voice
from galdr.regi.composer import package_lang
from galdr.runtime.profiles import RuntimeProfile, load_profile

# Format 1 has no field for the language that is listened for. Its English
# scenarios are heard as American English, as they always have been.
FORMAT_1_HEARD = {"en-GB": "en-US"}


def speech_languages(game: Game) -> tuple[str, str]:
    """The language a game is heard in and the one it is spoken in.

    Returns:
        The speech recognizer's language and the synthesizer's, from the
        game's language package: ``stt.locale`` and ``tts.language``.
    """
    if game.package is not None:
        pack = package_lang(game.package.compiled).pack
        return pack.stt.locale, pack.tts.language
    pack = load_lang(game.scenario.language, game.scenario.lang_override).pack
    return FORMAT_1_HEARD.get(pack.locale, pack.stt.locale), pack.tts.language


def spoken_voices(compiled: CompiledPackage) -> dict[str, Voice]:
    """The voices the game speaks in, by where they stand in ``voices.yaml``."""
    ids = {member.voice for member in compiled.cast.members.values()}
    for scene in compiled.scenes.values():
        ids.update(scene.voices.values())
    voices = {f"voices.{ident}": compiled.voices.voices[ident] for ident in sorted(ids)}
    system = compiled.voices.system
    if compiled.game.announcer is not None and system is not None and system.announcer is not None:
        voices["system.announcer"] = system.announcer
    return voices


def unbound_voices(
    compiled: CompiledPackage, profile: RuntimeProfile, name: str
) -> list[PackageIssue]:
    """The voices without a name at the speech provider of a profile or of its budget fallback.

    Args:
        compiled: The game.
        profile: The runtime profile.
        name: What the profile was asked for as, for the messages.

    Returns:
        One issue per voice and provider. None for a provider without voices
        of its own, such as the console, and for a profile without speech.
    """
    profiles = {name: profile}
    if profile.budget is not None:
        profiles[profile.budget.fallback] = load_profile(profile.budget.fallback)
    speaks: dict[str, str] = {}  # the provider's key, and the first profile that speaks with it
    for asked, one in profiles.items():
        if one.speech.synthesis is not None and (key := one.speech.synthesis.binding):
            speaks.setdefault(key, asked)
    return [
        PackageIssue(
            code="err.missing_binding", file="voices.yaml",
            message=(f"{where} has no voice at {key}, which the runtime profile '{asked}' speaks "
                     f"with; add {where}.bind.{key}."))
        for key, asked in speaks.items()
        for where, voice in spoken_voices(compiled).items() if key not in voice.bind
    ]
