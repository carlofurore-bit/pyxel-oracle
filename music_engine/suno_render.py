"""
music_engine/suno_render.py  (v5 — clean architecture)
======================================================
Uses kie.ai's Suno V5 API for music generation.

ARCHITECTURE:
  - This file handles MUSIC ONLY (genre + mood + theory + solos)
  - SFX = handled by sfx_mixer.py via Freesound (separate pipeline)
  - Vocal samples = handled by sfx_mixer.py via second Suno call (separate pipeline)
  - No SFX or vocal sample instructions leak into the music prompt.

SETUP:
  Set: $env:KIE_API_KEY = "your_key"
  Cost: ~$0.03-0.05 per song via kie.ai
"""

import os
import re
import time
import random
import requests
from typing import Optional

KIE_BASE      = "https://api.kie.ai"
POLL_INTERVAL = 5
MAX_WAIT      = 300

# ─────────────────────────────────────────────────────────────────────────────
# GENRE × MOOD → SPECIFIC REFERENCE STYLE
# Each combination maps to a real-world reference Suno knows well.
# One strong reference > many generic descriptors.
# ─────────────────────────────────────────────────────────────────────────────

GENRE_MOOD_REFERENCE = {
    "anime": {
        "aggressive":  "like Shinzou wo Sasageyo from Attack on Titan, heavy double bass drums, staccato strings with tremolo, brass fanfare hits, sudden dynamic shifts from pp to ff, chromatic runs in the strings, timpani rolls before each section",
        "triumphant":  "like You Say Run from My Hero Academia, ascending brass melody over string ostinato, snare build to full orchestral fortissimo, key change up a half step in the final chorus, layered french horns",
        "euphoric":    "like Gurenge from Demon Slayer, fast distorted power chords with palm muting, driving double-time drums, sudden breakdowns to clean arpeggios then back to full power, syncopated bass",
        "melancholic": "like Dango Daikazoku from Clannad, rubato piano with sustain pedal, gentle pizzicato strings entering at the second phrase, dynamic swells from piano to mezzo-forte, suspended chords resolving late",
        "romantic":    "like Brand New World from One Piece, warm acoustic guitar arpeggios building to full band, tambourine on upbeats, major 7th chords with added 9ths, counter-melody in the strings",
        "peaceful":    "like Kaikai Kitan from Jujutsu Kaisen, syncopated snare ghost notes, muted electric guitar stabs, walking bass with chromatic passing tones, unexpected chord substitutions",
        "mysterious":  "like L Theme from Death Note, minor 2nd intervals in the piano, sparse reverb-heavy plucked strings, polyrhythmic percussion, diminished arpeggios, silence as an instrument",
        "tense":       "like Unravel from Tokyo Ghoul, 7/8 time feel in the verses, distorted guitar with heavy delay, bass drops to sub frequencies, crescendo builds over 16 bars, tritone intervals",
    },
    "rock": {
        "aggressive":  "like Thunderstruck by AC/DC, galloping 16th note guitar riff, tight palm-muted chugging, call-and-response between guitars, snare rimshots to full backbeat, pentatonic shred runs",
        "triumphant":  "like We Will Rock You by Queen, stomp-stomp-clap percussion, layered vocal-like guitar harmonies, ascending chord progression building each section, arena reverb on everything",
        "euphoric":    "like Everlong by Foo Fighters, open chord jangle with octave pedal, double-tracked guitars panned hard left and right, ride cymbal shimmer, unexpected key change in the bridge",
        "melancholic": "like Stairway to Heaven by Led Zeppelin, fingerpicked acoustic intro evolving to full electric, gradual instrument additions every 8 bars, 12-string acoustic texture, dynamic arc from whisper to roar",
        "romantic":    "like I Don't Want to Miss a Thing by Aerosmith, string pad swells under clean guitar arpeggios, delayed snare entrance, soaring melody with bent notes, key change for final chorus",
        "peaceful":    "like Comfortably Numb by Pink Floyd, sustained reverb guitar, gentle bass pedal notes, atmospheric synth pads, slow tempo rubato feel, wide stereo imaging",
        "mysterious":  "like Schism by Tool, irregular meter alternating 5/8 and 7/8, low-tuned bass harmonics, tribal tom patterns, dissonant chord clusters resolving to unison, crescendo over 32 bars",
        "tense":       "like Hysteria by Muse, driving 16th note bass riff, octave guitar stabs, electronic glitch percussion, minor key with chromatic bass movement, dramatic stops and restarts",
    },
    "eurobeat": {
        "aggressive":  "like Deja Vu by Dave Rodgers, detuned supersaw lead over four-on-the-floor kick at 160 BPM, offbeat hi-hat driving, bass synth octave jumps, filter sweep builds before each drop",
        "triumphant":  "like Running in the 90s by Max Coveri, major key supersaw melody ascending in thirds, euphoric lift at the chorus with added octave layer, sidechained bass pulse, brass stab accents",
        "euphoric":    "like Night of Fire by Niko, peak energy kick-hat pattern, arpeggiated synth climbing chromatic scale, big reverb clap on 2 and 4, synth solo with pitch wheel bends",
        "melancholic": "like Forever Young by Symbol, minor key supersaw with vibrato, emotional string pad underneath, tempo-synced delay on the lead, sparse breakdowns to piano only",
        "romantic":    "like Remember Me by Leslie Parish, soft saw pad chords, gentle arpeggiated synth, four-on-the-floor at lower velocity, warm detuned lead melody, romantic string layers",
        "peaceful":    "like Take Me Higher by Dave Rodgers, gentle build from soft arpeggios to full eurobeat, melodic bass movement, bright major chords, shimmering hi-hats",
        "mysterious":  "like Spitfire by Go2, phrygian mode lead melody, dark pad swells, filtered bass growl, reverse cymbal builds, unexpected harmonic minor resolution",
        "tense":       "like Don't Stop the Music by Lou Grant, rising filter cutoff over 8 bars, staccato synth stabs in minor, accelerating arpeggio pattern, snare roll to drop",
    },
    "funk": {
        "aggressive":  "like Get Up Offa That Thing by James Brown, tight muted guitar 16th note scratches, horn section staccato hits on the and-of-2, ghost snare notes between backbeats, syncopated bass slaps and pops",
        "triumphant":  "like September by Earth Wind & Fire, bright brass riff in major 9th voicings, walking bass to slap transitions, hand claps layered with snare, ascending horn line in the chorus, string section swells",
        "euphoric":    "like Uptown Funk by Bruno Mars, half-time feel drums with tight hi-hat, muted guitar scratches on every 16th, brass stabs answering the vocal melody, bass groove with chromatic approach notes",
        "melancholic": "like Purple Rain by Prince, minor 9th chord voicings on electric piano, sustained guitar feedback with whammy bar, syncopated kick pattern, string pad building underneath, dynamic from intimate to anthemic",
        "romantic":    "like Let's Get It On by Marvin Gaye, warm Fender Rhodes with tremolo, walking bass with ghost notes, brushed snare with cross-stick on 4, subtle congas, major 7 sharp 11 voicings",
        "peaceful":    "like Back Pocket by Vulfpeck, extreme dynamic control barely above a whisper, staccato bass plucks, minimal drum machine with rimclick, one-note keyboard stab, space between notes is everything",
        "mysterious":  "like Chameleon by Herbie Hancock, hypnotic two-chord vamp Bb7 to Eb7, clavinet through wah pedal, synth bass with portamento, polyrhythmic hi-hat pattern, gradual textural additions",
        "tense":       "like Can't Stop by Red Hot Chili Peppers, funk-rock driving 8th note bass riff, wah guitar doubling the bass rhythm, tom-heavy drum pattern, octave jumps in the bass during chorus, sudden stops",
    },
    "rap": {
        "aggressive":  "like DNA by Kendrick Lamar, distorted 808 bass hitting in triplets, sparse dark piano stab on beat 1, aggressive hi-hat rolls speeding up before drops, sub-bass so low it rattles, minimal and menacing",
        "triumphant":  "like Stronger by Kanye West, pitched vocal sample chopped and looped, layered synths building each 4 bars, punchy sidechain-compressed kick, triumphant string stab, anthem energy with trap hi-hats",
        "euphoric":    "like God's Plan by Drake, bouncy dancehall-influenced riddim, steel drum melody, swung hi-hats with open hat accents, warm sub bass, positive major key, clap on 3 instead of standard 2 and 4",
        "melancholic": "like Lucid Dreams by Juice WRLD, sad guitar sample with heavy reverb, 808 bass sliding between notes with portamento, trap hi-hats with triplet fills, emo melody pitched down, spacious mix",
        "romantic":    "like Thinkin Bout You by Frank Ocean, smooth chord pads with neo-soul voicings, quiet kick and snare, warm analog bass, delay throws on vocal snippets, Cmaj9 to Am7 progressions",
        "peaceful":    "like lo-fi hip hop study beats, vinyl crackle texture, jazzy piano chords with imperfect timing, tape-saturated drums, upright bass sample, rain ambience, major 7th chords",
        "mysterious":  "like Stargazing by Travis Scott, massive reverbed synth swells, pitched-down 808 bass, sporadic hi-hat patterns, autotuned vocal texture as instrument, dark ambient pad, unpredictable arrangement",
        "tense":       "like War by Pop Smoke, Brooklyn drill bass slide pattern, 808 glides between notes, aggressive snare with distortion, minimal dark piano loop, relentless energy, UK drill influence",
    },
    "jazz": {
        "aggressive":  "like Moanin by Art Blakey, driving swing tempo, walking bass in 4, aggressive saxophone runs over ii-V-I changes, snare accents on 4, piano comping with sharp 9 voicings, drum fills crossing bar lines",
        "triumphant":  "like Sing Sing Sing by Benny Goodman, full big band blast in unison, brass section in tight voiced triads, driving tom-tom pattern, clarinet solo over rhythm section, shout chorus at the climax",
        "euphoric":    "like Oye Como Va by Tito Puente, Afro-Cuban montuno piano pattern, timbales driving the groove, brass riffs in major, bass tumbao pattern, congas and bongos layered, call and response between sections",
        "melancholic": "like Peace Piece by Bill Evans, solo piano rubato, sustained pedal letting harmonics ring, modal exploration over a single bass note, spacious dynamics barely above pianissimo, overtone-rich voicings",
        "romantic":    "like My Funny Valentine by Chet Baker, muted trumpet with breathy tone, brushed snare in waltz time, upright bass in half notes, piano fills between trumpet phrases, rubato sections",
        "peaceful":    "like So What by Miles Davis, modal D dorian vamp, walking bass with relaxed swing feel, ride cymbal as main timekeeper, sparse piano voicings mostly 4ths, trumpet with Harmon mute, wide dynamics",
        "mysterious":  "like Goodbye Pork Pie Hat by Mingus, chromatic bass movement under altered dominant chords, muted trumpet with plunger, brushes on snare, tritone substitutions, whole tone scale passages",
        "tense":       "like Birdland by Weather Report, synth bass ostinato in shifting meters, layered keyboard textures, tension-release harmonic rhythm speeding up, electric piano and synth trading lines, building to climax",
    },
    "classical": {
        "aggressive":  "like Symphony No 5 first movement by Beethoven, four-note motif developed through fragmentation, full orchestral tuttis with sforzando accents, timpani rolls, double bass tremolo, brass in octaves",
        "triumphant":  "like New World Symphony finale by Dvorak, soaring horn melody over string tremolo, full orchestral crescendo to fortissimo, snare drum adding military energy, modulation to relative major for triumph",
        "euphoric":    "like Waltz of the Flowers by Tchaikovsky, sweeping 3/4 string melody, harp glissandos between phrases, woodwind counter-melodies in thirds, dynamic contrast from pp to ff, cadenza-like passages",
        "melancholic": "like Nocturne Op 9 No 2 by Chopin, expressive rubato piano, left hand broken chord arpeggios, right hand singing melody with ornamental turns, dynamic shaping on each phrase, bel canto style",
        "romantic":    "like Clair de Lune by Debussy, impressionist voicings with added 9ths and 11ths, flowing arpeggiated figures, tempo flexibility, pedal tone sustain creating harmonic ambiguity, pianissimo dynamics",
        "peaceful":    "like Gymnopedie No 1 by Satie, sparse piano in 3/4, simple melody over modal harmony, very slow tempo, no crescendo or dramatic gesture, meditative repetition, wide voicing spacing",
        "mysterious":  "like String Quartet No 8 by Shostakovich, DSCH motif repeated obsessively, sul ponticello bowing creating eerie harmonics, sudden dynamic contrasts, fugal entries building tension, unresolved dissonance",
        "tense":       "like Time from Inception by Hans Zimmer, low string ostinato building in layers, brass swells over 16 bars, electronic pulse underneath orchestra, massive crescendo to full tutti, rhythmic displacement",
    },
    "country": {
        "aggressive":  "like Folsom Prison Blues by Johnny Cash, boom-chicka train rhythm guitar, walking bass in root-fifth pattern, lead guitar bends on the blue notes, driving brushed snare, raw vocal energy",
        "triumphant":  "like Friends in Low Places by Garth Brooks, big open chord strumming building to full band, pedal steel swells, sing-along chorus structure, bass walk-ups between chords, kick drum driving on 1 and 3",
        "euphoric":    "like Country Girl by Luke Bryan, modern production with programmed kick and live guitars, banjo roll patterns, electric guitar twang with slapback delay, gang vocal hooks, feel-good major key",
        "melancholic": "like Jolene by Dolly Parton, fingerpicked acoustic guitar in 4/4, modal minor melody, minimal instrumentation building slowly, fiddle entering in verse 2, emotional dynamic from solo to full band",
        "romantic":    "like Live Like You Were Dying by Tim McGraw, gentle acoustic fingerpicking, pedal steel melody in the spaces, light brush drums, string pad swell at the chorus, major key with borrowed minor chords",
        "peaceful":    "like Take Me Home Country Roads by John Denver, open tuning acoustic guitar, simple bass root notes, harmonica melody, gentle shaker percussion, folk-style 4/4, singable pentatonic melody",
        "mysterious":  "like Tennessee Whiskey by Chris Stapleton, slow blues-rock groove, overdriven guitar sustained notes, bass following guitar riff, sparse drums with fills only at transitions, soulful bent notes",
        "tense":       "like Hotel California by Eagles, minor key fingerpicked intro building to full band, 12-string acoustic layered with electric, tense harmonic minor scale, dual guitar harmonies in the outro",
    },
    "cinema": {
        "aggressive":  "like Duel of the Fates from Star Wars, driving ostinato in strings and brass, massive choir in unison rhythm, timpani and bass drum accents, irregular metric groupings, brass fanfares over string tremolo",
        "triumphant":  "like Now We Are Free from Gladiator, soaring ethnic vocal melody over orchestral bed, gentle percussion building to full score, modulation to brighter key at climax, emotional string countermelody",
        "euphoric":    "like Married Life from Up, playful pizzicato strings leading to full legato melody, waltz feel with rubato, instrument additions every phrase building joy, unexpected minor turn then back to major",
        "melancholic": "like Schindler's List Theme by John Williams, solo violin over sparse piano, rubato timing with breath-like phrasing, orchestral swells in the reprise, devastating simplicity, minor key with major resolution",
        "romantic":    "like My Heart Will Go On from Titanic, tin whistle melody over string pad, building from solo instrument to full orchestral arrangement, key change for emotional peak, soaring legato strings",
        "peaceful":    "like The Shire theme from Lord of the Rings, pastoral woodwinds over gentle string accompaniment, folk-like simplicity, 6/8 lilting rhythm, warm french horn melody, nature-evoking timbres",
        "mysterious":  "like Inception main theme by Hans Zimmer, deep brass swells over electronic pulse, time-stretched textures, slow harmonic rhythm on tritone intervals, subwoofer frequencies, massive reverb space",
        "tense":       "like No Time to Die score, sparse piano motif repeated with growing orchestration, electronic bass pulses, string harmonics creating unease, sudden sforzando hits, unresolved dominant chord",
    },
}

GENRE_SOLO_STYLE = {
    "anime":     "include a charging solo section where all instruments go quiet except one playing expressively alone, then all instruments return triumphantly at full power",
    "rock":      "include a charging solo where the band drops out, one instrument plays alone building intensity, then the full band crashes back in",
    "eurobeat":  "include a solo break where everything drops except one lead sound soaring alone, then the full arrangement returns with energy",
    "funk":      "include a solo break where the band goes quiet, one instrument plays alone in the spotlight, then the full groove slams back",
    "rap":       "include a break where the beat drops out, a single melody plays alone, then everything hits back hard",
    "jazz":      "include a solo section where the rhythm section goes quiet, one instrument improvises freely, then the full band swings back together",
    "classical": "include a cadenza where the orchestra pauses, one instrument plays expressively alone, then the full orchestra returns fortissimo",
    "country":   "include a solo break where the band drops to silence, one instrument plays alone, then the full band kicks back in",
    "cinema":    "include a solo passage where the orchestra thins to a single instrument playing emotionally, then the full score returns with power",
}

MODE_FOR_GENRE = {
    "eurobeat": "minor", "rock": "minor", "anime": "minor", "classical": "major",
    "jazz": "minor", "country": "major", "rap": "minor", "funk": "major",
    "cinema": "minor",
}

# ─────────────────────────────────────────────────────────────────────────────
# PRODUCTION EFFECTS — per-genre cinematic/SFX texture that Suno can render
# These make tracks sound produced rather than flat/generic.
# ─────────────────────────────────────────────────────────────────────────────

PRODUCTION_EFFECTS = {
    "eurobeat":  "filter sweep risers before drops, sidechain-pumped pads, reverse cymbal builds, stutter-edit glitch transitions",
    "rock":      "feedback swells, reverse cymbal builds, room-mic drum ambience, tape-saturated crunch, power chord stabs with silence between",
    "anime":     "reverse orchestral swells, cinematic bass rumble impacts, shimmering bell risers, dramatic silence before the drop, orchestral stinger hits",
    "funk":      "wah-pedal sweeps, phaser on the rhythm guitar, vinyl crackle texture, horn stabs with reverb throws, ghost-note snare rolls",
    "rap":       "808 bass glides, reversed vocal chops, tape-stop effects, vinyl crackle, distorted siren risers, beat drops to silence then slams back",
    "jazz":      "brush-to-stick transitions on drums, natural room reverb, piano sustain-pedal resonance, muted trumpet with plunger wah, subtle tape warmth",
    "classical": "orchestral swells from pianissimo to fortissimo, timpani rolls into silence, pizzicato surprise accents, tremolo strings building tension, massive tutti impacts",
    "country":   "slapback echo on guitar, pedal steel bends and slides, fiddle tremolo, subtle room reverb, bass walk-up transitions between sections",
    "cinema":    "sub-bass rumble that shakes the room, reverse orchestral hits, massive reverb-space impacts, electronic pulse underneath orchestra, Shepard tone risers creating endless tension",
}

# ─────────────────────────────────────────────────────────────────────────────
# RHYTHM HINTS — per-mood rhythmic intensity/character for Suno
# Written in production language, NOT theory language.
# ─────────────────────────────────────────────────────────────────────────────

RHYTHM_HINTS = {
    "aggressive":  "drums hitting hard with fills every 4 bars, double-time sections, accelerating hi-hat rolls, unexpected rhythmic breaks then explosive returns",
    "triumphant":  "powerful marching rhythm building in layers, cymbal crashes marking each section peak, tom fills driving forward momentum",
    "euphoric":    "driving upbeat rhythm with energy that never lets up, claps and percussion layers building, off-beat accents creating infectious groove",
    "melancholic": "sparse delicate rhythm with breathing space, brushed drums, ghost notes felt more than heard, rubato passages where time stretches",
    "mysterious":  "unpredictable sparse rhythm with unexpected pauses, irregular accents that keep the listener guessing, sudden silence used as instrument",
    "tense":       "tight anxious rhythm building pressure relentlessly, snare rolls crescendo-ing, kick drum pattern getting denser each section, no release until the end",
    "romantic":    "gentle flowing rhythm like a heartbeat, soft brushed drums, subtle syncopation that breathes with the melody, tender and unhurried",
    "peaceful":    "minimal barely-there rhythm, soft percussion like distant wind chimes, spacious and meditative, silence between notes as important as the notes themselves",
}


def clean_prompt_of_sfx_and_vocals(prompt):
    """Remove SFX and vocal sample descriptions from the music prompt."""
    patterns = [
        r'(?:with\s+)?(?:sound\s+effects?|sfx)\s*[:;]\s*[^,\.]+[,\.]?',
        r'(?:con\s+)?(?:effetti?\s+(?:sonori?|speciali?))\s*[:;]?\s*[^,\.]+[,\.]?',
        r'(?:with\s+)?(?:vocal\s+samples?|spoken\s+(?:word|vocal)s?)\s*[:;]?\s*[^,\.]+[,\.]?',
        r'(?:include|featuring|with)\s+(?:monkey|ferrari|engine|thunder|scream|roar|explosion)[^,\.]*[,\.]?',
        r'(?:rombo|urla|tuono|esplosione|grida)\s+(?:di\s+)?[^,\.]*[,\.]?',
        r'"[^"]{1,50}"\s*(?:whispered|shouted|spoken|said|detto|sussurrato)?[,\.]?',
    ]
    cleaned = prompt
    for pat in patterns:
        cleaned = re.sub(pat, '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s*,\s*,\s*', ', ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(' ,.')
    return cleaned


def strip_artist_references(prompt):
    """Remove 'like X by Y' artist/song references that trigger Suno's sensitive word filter."""
    # "like Song Name by Artist Name, " → remove up to the first comma after the artist
    cleaned = re.sub(
        r'like\s+[A-Z][^,]{2,60}\s+by\s+[A-Z][^,]{2,60},\s*',
        '', prompt, flags=re.IGNORECASE
    )
    # Also catch "like Song Name from Movie/Show, "
    cleaned = re.sub(
        r'like\s+[A-Z][^,]{2,60}\s+from\s+[A-Z][^,]{2,60},\s*',
        '', cleaned, flags=re.IGNORECASE
    )
    # Clean up double spaces/commas
    cleaned = re.sub(r'\s*,\s*,\s*', ', ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(' ,.')
    return cleaned


def count_references_in_prompt(prompt):
    """Count specific song/artist references in user prompt."""
    patterns = [
        r'(?:like|similar\s+to|inspired\s+by|style\s+of|come)\s+\w+',
        r'\w+\s+style',
        r'(?:simile\s+a|ispirato\s+a|tipo)\s+\w+',
    ]
    count = 0
    for pat in patterns:
        count += len(re.findall(pat, prompt.lower()))
    return count


def build_prompt(meta):
    """
    Build a precision Suno V5 prompt.
    
    MODES:
    - Pure instrumental: music only, no vocals
    - Anime J-pop hook: vocal samples become lyrics IN the main song (one Suno call)
    - Full vocals: user lyrics with singing throughout
    - Other: instrumental (vocal samples handled separately by sfx_mixer)
    """
    genre = meta.get("genre", "rock")
    key = meta.get("key", "C")
    bpm = meta.get("bpm", 120)
    mood = meta.get("mood", "melancholic")
    mode = MODE_FOR_GENRE.get(genre, "minor")
    is_instrumental = meta.get("instrumental", True)
    has_sfx = bool(meta.get("_sfx_list"))
    vocal_mode = meta.get("_vocal_mode", "chorus")  # "jpop_hook" or "chorus"
    vocal_text = meta.get("_vocal_text", "")

    sections = meta.get("sections", [])
    chord_hint = ""
    if sections:
        prog = sections[0].get("progression", [])
        if prog:
            unique = list(dict.fromkeys(prog[:4]))[:3]
            chord_hint = f"chord progression {' - '.join(unique)}"

    solo = GENRE_SOLO_STYLE.get(genre, "include a solo section")
    intro_hint = "dramatic building intro with a pause before the drop, " if has_sfx else ""

    # ── ANIME J-POP MODES ──
    # jpop_hook: sung with Japanese filler, vocals as background texture
    # jpop_rap: rapid-fire rap delivery with Japanese flow
    # Both integrate lyrics directly in the main Suno call (one call, no welding)
    voice_gender = meta.get("_voice_gender", "male")
    voice_hint = f"{voice_gender} voice, {voice_gender} vocalist" if not is_instrumental else ""

    if vocal_mode in ("jpop_hook", "jpop_rap") and vocal_text and genre == "anime":
        phrases = [p.strip() for p in vocal_text.split(",") if p.strip()]
        if phrases:
            jp_fillers = [
                "sorekara unmei no", "hikari ga terasu", "kokoro no naka de",
                "tatakae tatakae", "ima koso toki da", "yami wo kirisake",
                "chikara wo misero", "kaze ga fuku nara", "sono te de tsukame",
                "dare mo tomerarenai", "saa ikuzo", "owari wa nai",
            ]
            random.shuffle(jp_fillers)

            lines = []
            for i, phrase in enumerate(phrases):
                f = jp_fillers[i % len(jp_fillers)]
                lines.append(f"{f}... {phrase}!")

            jpop_lyrics = (
                "[Verse]\n" + "\n".join(lines) +
                "\n\n[Chorus]\n" + "\n".join(f"{p}!" for p in phrases) +
                "\n" + "\n".join(f"{p}!" for p in phrases) +
                "\n\n[Verse 2]\n" + "\n".join(lines)
            )
            is_instrumental = False
            meta["_jpop_lyrics"] = jpop_lyrics

            # Vocal style hint depends on mode
            if vocal_mode == "jpop_rap":
                meta["_jpop_vocal_hint"] = (
                    f"{voice_gender} rapper, fast rhythmic J-rap delivery, "
                    f"vocals secondary to the instrumental, not the star of the show, "
                    f"like a rap verse over an anime OST, background vocal energy"
                )
            else:
                meta["_jpop_vocal_hint"] = (
                    f"{voice_gender} vocalist, vocals as background texture not lead, "
                    f"instrumental dominates, voice sits behind the music, "
                    f"sung hooks blend into the arrangement, not star of the show"
                )
            print(f"[PROMPT] {vocal_mode}: {len(phrases)} phrases, {voice_gender} voice")

    vocal_tag = "no vocals, instrumental only" if is_instrumental else f"with {voice_hint}" if voice_hint else "with vocals"

    # ══════════════════════════════════════════════════════════════════
    # CUSTOM PROMPT MODE
    # ══════════════════════════════════════════════════════════════════
    custom = meta.get("_custom_prompt")
    if custom:
        cleaned = clean_prompt_of_sfx_and_vocals(custom)
        parts = []
        if intro_hint:
            parts.append(intro_hint.rstrip(", "))
        parts.append(cleaned)
        if "solo" not in cleaned.lower():
            parts.append(solo)
        cl = cleaned.lower()
        if "bpm" not in cl:
            parts.append(f"{bpm} BPM")
        if "key" not in cl:
            parts.append(f"key of {key} {mode}")
        if chord_hint and "chord" not in cl:
            parts.append(chord_hint)
        parts.append(vocal_tag)
        parts.append("professional studio quality mix")
        prompt = ", ".join(parts)
        if len(prompt) > 500:
            prompt = prompt[:497] + "..."
        return prompt

    # ══════════════════════════════════════════════════════════════════
    # AUTO MODE (genre/mood → reference + production SFX + rhythm)
    # ══════════════════════════════════════════════════════════════════
    genre_refs = GENRE_MOOD_REFERENCE.get(genre, {})
    reference = genre_refs.get(mood, f"{genre}, {mood}")
    sfx_texture = PRODUCTION_EFFECTS.get(genre, "")
    rhythm_feel = RHYTHM_HINTS.get(mood, "")

    parts = []
    if intro_hint:
        parts.append(intro_hint.rstrip(", "))
    parts.append(reference)
    parts.append(solo)

    # ── Production effects + rhythm (fit within 500 char budget) ──
    # After stripping artist refs, we have ~170 chars of budget.
    # Prioritize: rhythm first (more impactful), then SFX if room.
    core = ", ".join(parts)
    tail = f", {bpm} BPM, key of {key} {mode}"
    if chord_hint:
        tail += f", {chord_hint}"
    tail += f", {vocal_tag}, professional studio quality mix, full arrangement"

    budget = 497 - len(core) - len(tail)
    extras = []
    if rhythm_feel and budget > 40:
        extras.append(rhythm_feel)
        budget -= len(rhythm_feel) + 2
    if sfx_texture and budget > 40:
        extras.append(sfx_texture)

    prompt = core
    if extras:
        prompt += ", " + ", ".join(extras)
    prompt += tail

    if len(prompt) > 500:
        prompt = prompt[:497] + "..."
    return prompt


def build_tags(meta):
    """Build Suno style tags."""
    genre = meta.get("genre", "rock")
    mood = meta.get("mood", "melancholic")
    bpm = meta.get("bpm", 120)
    is_instrumental = meta.get("instrumental", True)
    tag_map = {
        "eurobeat": "eurobeat, synthwave, electronic",
        "funk": "funk, soul, groove", "rap": "hip hop, trap, beat",
        "rock": "rock, hard rock", "anime": "anime, j-pop, cinematic",
        "jazz": "jazz, swing", "classical": "classical, orchestral",
        "country": "country, folk",
        "cinema": "cinematic, film score, orchestral, soundtrack",
    }
    tags = tag_map.get(genre, "music")
    tags += ", instrumental" if is_instrumental else ", vocal"
    if bpm > 140: tags += ", high tempo, energetic"
    elif bpm < 80: tags += ", slow, atmospheric"
    mood_tags = {"aggressive":"aggressive, intense","euphoric":"uplifting, euphoric",
                 "melancholic":"melancholic, emotional","mysterious":"dark, mysterious"}
    tags += ", " + mood_tags.get(mood, "")
    return tags


# ─────────────────────────────────────────────────────────────────────────────
# KIE.AI API
# ─────────────────────────────────────────────────────────────────────────────

def _headers(api_key):
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}


def kie_generate(prompt, tags, api_key, meta=None):
    """
    Submit music generation to kie.ai Suno V5. Returns taskId or None.
    
    In Suno custom mode:
      prompt field = LYRICS (what gets sung)
      style field  = MUSICAL DESCRIPTION (how it sounds)
    """
    meta = meta or {}
    song_title = meta.get("song_title") or "Pyxel Oracle"
    lyrics = meta.get("lyrics")
    is_instrumental = meta.get("instrumental", True)
    jpop_lyrics = meta.get("_jpop_lyrics")
    has_custom = bool(meta.get("_custom_prompt"))

    # NOTE: do NOT override prompt with raw custom_prompt here.
    # build_prompt() already processed _custom_prompt (cleaned SFX, added theory, etc.)
    # The `prompt` argument already contains the cleaned version.

    if lyrics and not is_instrumental:
        prompt = prompt.replace("no vocals, instrumental only", "").strip(", ")
    if len(prompt) > 495:
        prompt = prompt[:492] + "..."

    # ── J-POP HOOK/RAP MODE ──
    # prompt field = short description prefix + lyrics (what gets sung)
    # style field = short style TAGS (not full sentences — KIE rejects long style)
    if jpop_lyrics:
        vocal_hint = meta.get("_jpop_vocal_hint", "")

        # Short description prefix before lyrics (Suno reads this as context)
        genre_refs = GENRE_MOOD_REFERENCE.get(meta.get("genre", "anime"), {})
        ref = genre_refs.get(meta.get("mood", "aggressive"), "anime battle OST")
        desc_prefix = f"{ref}, {meta.get('bpm', 120)} BPM, key of {meta.get('key', 'C')}"
        if len(desc_prefix) > 150:
            desc_prefix = desc_prefix[:147] + "..."

        prompt_field = desc_prefix + "\n\n" + jpop_lyrics
        if len(prompt_field) > 500:
            prompt_field = prompt_field[:497] + "..."

        # Style = SHORT tags only (KIE has a length limit on this field)
        voice_g = meta.get("_voice_gender", "male")
        vocal_mode = meta.get("_vocal_mode", "jpop_hook")
        if vocal_mode == "jpop_rap":
            final_tags = f"anime, j-rap, {voice_g} rapper, fast rhythmic, background vocals, energetic"
        else:
            final_tags = f"anime, j-pop, {voice_g} vocal, background vocals, cinematic, energetic"

        use_custom_mode = True
        is_instrumental = False
        print(f"[kie.ai] J-pop mode: prompt ({len(prompt_field)}), style: '{final_tags}'")
    elif lyrics and not is_instrumental:
        # Full lyrics mode
        prompt_field = prompt + "\n\n[Verse]\n" + lyrics[:300]
        if len(prompt_field) > 500:
            prompt_field = prompt_field[:497] + "..."
        use_custom_mode = True
        final_tags = tags
    else:
        # Normal mode (instrumental or no custom)
        prompt_field = prompt
        use_custom_mode = has_custom or bool(lyrics)
        final_tags = tags

    neg_tags = (
        "vocals, singing, lyrics, spoken word, choir singing with words, lo-fi, noise, clipping"
    ) if is_instrumental else "lo-fi, noise, clipping, distorted, low quality"

    # Strip artist/song references that trigger Suno's sensitive word filter
    prompt_field = strip_artist_references(prompt_field)

    payload = {
        "prompt": prompt_field, "style": final_tags, "title": song_title,
        "customMode": use_custom_mode, "instrumental": is_instrumental,
        "model": "V5", "callBackUrl": "https://hook.pyxeloracle.com/suno",
        "negativeTags": neg_tags,
    }
    try:
        resp = requests.post(f"{KIE_BASE}/api/v1/generate", headers=_headers(api_key),
                             json=payload, timeout=30)
        data = resp.json()
        print(f"[kie.ai] Submit {resp.status_code}: {str(data)[:300]}")
        if resp.status_code in (200, 201):
            inner = data.get("data") or {}
            task_id = (inner.get("taskId") or inner.get("task_id") or
                       data.get("taskId") or data.get("task_id") or data.get("id"))
            if task_id:
                print(f"[kie.ai] Task ID: {task_id}")
                return str(task_id)
        error_msg = data.get("msg") or data.get("message") or data.get("error") or "Unknown"
        print(f"[kie.ai] Failed ({data.get('code', resp.status_code)}): {error_msg}")
        return None
    except Exception as e:
        print(f"[kie.ai] Submit error: {e}")
        return None


def kie_poll(task_id, api_key):
    """Poll kie.ai until complete. Returns audio URL or None."""
    start = time.time()
    text_success_since = None
    while time.time() - start < MAX_WAIT:
        try:
            resp = requests.get(f"{KIE_BASE}/api/v1/generate/record-info",
                                headers=_headers(api_key),
                                params={"taskId": task_id}, timeout=15)
            data = resp.json()
            outer = data.get("data", data)
            status = (outer.get("status") or "").upper()
            print(f"[kie.ai] Status: {status}")
            if status == "SUCCESS":
                suno_data = outer.get("response", {}).get("sunoData", [])
                if suno_data:
                    url = suno_data[0].get("audioUrl") or suno_data[0].get("sourceAudioUrl")
                    if url:
                        print(f"[kie.ai] Audio ready: {url[:80]}")
                        return url
            elif status in ("FAILED", "ERROR", "FAIL", "GENERATE_AUDIO_FAILED", "SENSITIVE_WORD_ERROR"):
                print(f"[kie.ai] Task failed with status: {status}")
                return None
            elif status == "TEXT_SUCCESS":
                # Suno generated text/lyrics, now rendering audio — be patient
                if text_success_since is None:
                    text_success_since = time.time()
                    print(f"[kie.ai] Text ready, waiting for audio render...")
                elif time.time() - text_success_since > 120:
                    print(f"[kie.ai] Audio render stuck after 120s in TEXT_SUCCESS")
                    return None
        except Exception as e:
            print(f"[kie.ai] Poll error: {e}")
        time.sleep(POLL_INTERVAL)
    print(f"[kie.ai] Timeout after {MAX_WAIT}s")
    return None


def download_audio(url):
    try:
        resp = requests.get(url, timeout=90)
        if resp.status_code == 200:
            print(f"[kie.ai] Downloaded {len(resp.content)//1024}KB")
            return resp.content
        print(f"[kie.ai] Download failed: {resp.status_code}")
        return None
    except Exception as e:
        print(f"[kie.ai] Download error: {e}")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def render_with_suno(midi_files, api_key=None):
    """Generate Suno V5 audio from midi_builder metadata."""
    if api_key is None:
        api_key = os.environ.get("KIE_API_KEY") or os.environ.get("SUNO_API_KEY")
    if not api_key:
        print("[kie.ai] No KIE_API_KEY set.")
        return None
    meta = midi_files.get("_meta", {})
    if not meta:
        return None
    prompt = build_prompt(meta)
    tags = build_tags(meta)
    print(f"[kie.ai] Genre: {meta.get('genre')} | Key: {meta.get('key')} | BPM: {meta.get('bpm')}")
    print(f"[kie.ai] Prompt: {prompt[:120]}...")
    task_id = kie_generate(prompt, tags, api_key, meta=meta)
    if not task_id:
        return None
    audio_url = kie_poll(task_id, api_key)
    if not audio_url:
        return None
    return download_audio(audio_url)


def is_available():
    return bool(os.environ.get("KIE_API_KEY") or os.environ.get("SUNO_API_KEY"))
