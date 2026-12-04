"""
Pyxel Oracle — CharacterBible Agent
v2 — Generates reference portrait images per character for IP-Adapter anchoring.
     Also detects book language for dialog bubble rendering.
"""

import json
import base64
import httpx
import asyncio
import io
import random

BIBLE_MODELS = {
    "budget":   "gpt-4o-mini",
    "standard": "gpt-4o",
    "premium":  "gpt-4o",
}


async def _post_openai_json_with_retry(
    *,
    openai_api_key: str,
    url: str,
    json_payload: dict | None = None,
    data_payload: dict | None = None,
    files_payload=None,
    timeout_s: int = 180,
    max_attempts: int = 6,
    base_delay_s: float = 2.0,
    error_context: str = "",
) -> dict:
    last_error: Exception | None = None
    headers = {"Authorization": f"Bearer {openai_api_key}"}
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json=json_payload,
                    data=data_payload,
                    files=files_payload,
                )
            if resp.status_code in {429, 500, 502, 503, 504}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:350]
                raise httpx.HTTPStatusError(
                    f"transient_openai_error status={resp.status_code} request_id={req_id} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.NetworkError, httpx.HTTPStatusError) as e:
            last_error = e
            if attempt >= max_attempts - 1:
                break
            delay_s = min(base_delay_s * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
            ctx = f" for {error_context}" if error_context else ""
            print(
                f"[character_bible] OpenAI retry {attempt + 1}/{max_attempts - 1}{ctx}: {e}. "
                f"Sleeping {delay_s:.1f}s"
            )
            await asyncio.sleep(delay_s)
        except Exception as e:
            last_error = e
            break
    if last_error:
        raise last_error
    raise RuntimeError("openai_request_failed")

BIBLE_SYSTEM = """
You are a manga character designer. Read the provided book text and extract
EVERY named character — no matter how briefly they appear.

CRITICAL: Categorize each character by how they ACTUALLY APPEAR in the story:
- "active": physically present in scenes, interacts with others, needs to be DRAWN
- "mentioned": only talked about, remembered, or referenced from past events.
- "background": appears briefly in a scene but has no dialog or plot role.

Output ONLY valid JSON with this exact schema — no preamble, no markdown:
{
  "book_language": "ISO 639-1 code of the book's language",
  "characters": {
    "CharacterName": {
      "presence":              "active | mentioned | background",
      "aliases":               ["other names this character goes by in the story"],
      "based_on":              "if character is explicitly based on a fictional character (e.g. 'Piccolo from Dragon Ball Z'), state the reference here. Otherwise null.",
      "age_appearance":        "e.g. young teen ~14, or middle-aged ~45",
      "gender_presentation":   "male | female | androgynous",
      "hair":                  "precise: length, color, style, notable details",
      "eyes":                  "precise: shape, color, expression default",
      "build":                 "height relative to others, body type",
      "skin":                  "tone description — include GREEN, BLUE, etc. if the character is non-human",
      "signature_outfit":      "default clothing — be very specific about colors and details",
      "distinctive_features":  "braces, scars, tattoos, glasses, piercings, accessories, always-worn items — EVERY minor detail matters",
      "expression_default":    "resting facial expression and energy",
      "voice_visual_cue":      "visual shorthand for how they speak",
      "transformations": {
        "state_name": {
          "trigger": "what causes this transformation",
          "visual":  "COMPLETE visual description of the transformed form",
          "revert":  "what causes them to return to default"
        }
      }
    }
  },
  "color_palette_notes": "overall story mood in colors",
  "world_visual_notes":  "architecture style, tech level, flora, atmosphere"
}

CRITICAL RULES:
- Include EVERY named character, even if they appear only ONCE.
- ALIASES: if a character is called by multiple names (e.g. "hero name" = "civilian name"),
  list ALL aliases. The primary key should be the most-used name.
  NEVER create separate entries for the same person under different names.
- OUTSIDE REFERENCES: if the text says a character IS or LOOKS LIKE a known
  fictional character (e.g. "Junior who was literally Piccolo", "looked like Goku"),
  set "based_on" to that reference AND apply that reference's canonical appearance:
  - Piccolo from Dragon Ball = GREEN SKIN, pointed ears, antennae, purple gi, tall muscular
  - Goku = spiky black hair, orange gi, muscular
  Treat the reference as the ground truth for appearance unless the text overrides it.
- MINOR DETAILS MATTER: braces on teeth, a specific ring, a bandage, glasses,
  a scar above the eyebrow — these make characters recognizable. ALWAYS include them.
- "presence" is MANDATORY and must be accurate.
- For "mentioned" characters, keep descriptions SHORT.
- For "active" characters, be hyper-specific. Vague = inconsistent art.
- If the book does not describe an attribute, INVENT a consistent visual.
- transformations: empty {} if the character never changes form.
- ALWAYS detect and return the book_language field.
- Output ONLY the JSON object.
"""

# ── Prompt for generating character reference portraits ───────────────────────
PORTRAIT_PROMPT_TEMPLATE = """Character reference sheet for {style} illustration.
SINGLE CHARACTER ONLY — {name}, front-facing portrait, neutral standing pose,
clean solid white background, full body visible from head to toe.

EXACT APPEARANCE — draw PRECISELY:
- Age: {age}
- Gender: {gender}
- Hair: {hair}
- Eyes: {eyes}
- Build: {build}
- Skin: {skin}
- Outfit: {outfit}
- Distinctive features: {features}
- Expression: {expression}

Style: {style_desc}

CRITICAL:
- NO text, NO words, NO labels anywhere in the image
- Clean white background, no patterns, no other characters
- This is a CHARACTER MODEL SHEET — the definitive visual reference
- Draw the character EXACTLY as described, every detail matters
"""

STYLE_DESCS = {
    "manga":          "Japanese manga art, clean ink linework, anime-influenced coloring, cel shading",
    "manhwa":         "Korean manhwa webtoon art, vibrant full color, thick dynamic outlines",
    "comic_book":     "American comic book art, bold ink outlines, dynamic superhero-style rendering",
    "childrens_book": "Children's book illustration, warm soft art style, rounded friendly character design",
}


def _extract_name_candidates(text: str) -> list[str]:
    """
    Extract character names from the FULL text using verb-proximity analysis.
    A "character" is a proper noun that DOES THINGS (speaks, thinks, moves, fights).
    Returns a clean, short list of high-confidence character names.
    """
    import re

    # ── Massive stop list: Italian + English + common nouns that get capitalized ──
    STOP = {
        # Italian determiners, prepositions, conjunctions, pronouns
        "Non", "La", "Il", "Ma", "Le", "Con", "Un", "Una", "Se", "Io", "Che",
        "Ogni", "Poi", "Si", "Lo", "In", "Di", "Da", "Per", "Era", "Quando",
        "Alla", "Dopo", "Forse", "Come", "Tra", "Dalla", "Del", "Dei", "Delle",
        "Sul", "Suo", "Sua", "Nel", "Nella", "Nei", "Fra", "Ora", "Quel",
        "Quello", "Quella", "Quei", "Senza", "Anche", "Ancora", "Dentro",
        "Sotto", "Sopra", "Fuori", "Dove", "Mentre", "Quasi", "Proprio",
        "Tutto", "Prima", "Molto", "Nulla", "Nessuno", "Aveva", "Eppure",
        "Sentiva", "Rispose", "Disse", "Tuttavia", "Hai", "Questo", "Questa",
        "Devo", "Sono", "Stava", "Gli", "Entrambi", "Perché", "Così", "Già",
        "Più", "Tra", "Verso", "Cui", "Sei", "Dai", "Vai", "Ecco", "Qui",
        "Allora", "Dunque", "Infatti", "Invece", "Quindi", "Eppure", "Anzi",
        "Però", "Oppure", "Grazie", "Bene", "Male", "Basta", "Niente",
        # Italian common nouns that appear capitalized at sentence start
        "Episodio", "Capitolo", "Parte", "Sezione", "Aspetta", "Terra",
        "Improvvisamente", "Improvviso", "Intanto", "Incredibilmente",
        "Finalmente", "Lentamente", "Rapidamente", "Silenzio", "Momento",
        "Tempo", "Notte", "Giorno", "Aria", "Acqua", "Fuoco", "Cielo",
        "Corpo", "Mano", "Occhi", "Forza", "Energia", "Potere", "Onda",
        "Attacco", "Difesa", "Colpo", "Pugni", "Denti", "Caos", "Dio",
        "Mondo", "Vita", "Morte", "Luce", "Ombra", "Buio", "Voce",
        "Mani", "Piedi", "Braccia", "Petto", "Testa", "Cuore", "Anima",
        "Alto", "Altra", "Altro", "Acciaio", "Equilibrio", "Opprimente",
        "Pronto", "Oscurità", "Istante", "Super", "Sussurra", "Pensa",
        "Mormora", "Incredibile",
        # English stop words
        "The", "And", "But", "His", "Her", "She", "Was", "Had", "Not", "You",
        "All", "Are", "Can", "Did", "Get", "Has", "Him", "How", "Its",
        "That", "This", "With", "From", "They", "Been", "Have", "Were",
        # Additional Italian noise at sentence start
        "Adesso", "Almeno", "Appena", "Attorno", "Beh", "Certo", "Chi",
        "Ciò", "Cosa", "Dagli", "Dal", "Dall", "Davanti", "Davvero", "Devi",
        "Dietro", "Essere", "Fece", "Ferma", "Fine", "Guardò", "Lei", "Lui",
        "Manco", "Mente", "Mica", "Paura", "Possiamo", "Posso", "Potete",
        "Qualcosa", "Sarò", "Secondo", "Sembra", "Sembrava", "Sempre",
        "Solo", "Stai", "Viene", "Voglio", "Vuoi", "Collina", "Centauro",
        "Grotta", "Biomedico", "Identità", "Equitazione", "Scossa",
        "Pianeta", "Completamente", "Decisa", "Distrazione", "Caduta",
        "Sfera", "Risveglio", "Titani", "Zoomer",
    }

    # ── Step 1: Find all capitalized words with occurrence counts ──
    words = re.findall(r'\b([A-ZÀ-Ú][a-zà-ú]{2,})\b', text)
    word_counts = {}
    for w in words:
        word_counts[w] = word_counts.get(w, 0) + 1

    # ── Step 2: Character verb proximity test ──
    # A real character name appears near verbs that humans do
    CHAR_VERBS = (
        r'(?:'
        # Past tense Italian
        r'disse|pensò|guardò|sorrise|rispose|esclamò|sussurrò|urlò|mormorò|'
        r'chiese|sospirò|gridò|annuì|corse|colpì|attaccò|parlò|rise|pianse|'
        r'andò|venne|fece|prese|mise|vide|sentì|capì|ruggì|lanciò|afferrò|'
        r'scattò|tremò|sogghignò|borbottò|bisbigliò|ringhiò|osservò|notò|'
        r'realizzò|decise|continuò|iniziò|fermò|rallentò|saltò|atterrò|'
        r'cadde|rimase|restò|tornò|uscì|entrò|aprì|chiuse|alzò|abbassò|'
        # Present tense Italian
        r'guarda|sorride|risponde|esclama|sussurra|urla|mormora|chiede|'
        r'grida|annuisce|corre|colpisce|attacca|parla|ride|piange|lancia|'
        r'afferra|scatta|trema|osserva|nota|decide|continua|inizia|ferma|'
        r'salta|atterra|cade|rimane|resta|torna|esce|entra|apre|chiude|'
        r'alza|abbassa|gira|volta|spinge|tira|scuote|interrompe|beve|'
        r'mangia|prende|mette|vede|sente|capisce|pensa|cerca|'
        # Auxiliary / state
        r'stava|era|aveva|si alzò|si voltò|si alza|si volta|lo guarda|'
        # English
        r'said|thought|looked|smiled|replied|shouted|whispered|asked|sighed|'
        r'nodded|stood|turned|ran|hit|attacked|spoke|laughed|cried|was|had'
        r')'
    )

    confirmed = set()
    probable = set()

    for w, count in word_counts.items():
        if w in STOP or len(w) <= 2:
            continue

        # Check: does this word appear as SUBJECT before a character verb?
        # Pattern: "Name verb" or "Name, verb" or "Name che verb"
        verb_pattern = re.compile(
            rf'\b{re.escape(w)}\b[\s,]+(?:che\s+)?{CHAR_VERBS}',
            re.IGNORECASE
        )
        verb_hits = len(verb_pattern.findall(text))

        # Also check: does the name appear in dialog attribution?
        # "disse Name" or "rispose Name" or "esclamò Name"
        attrib_pattern = re.compile(
            rf'(?:disse|rispose|esclamò|urlò|sussurrò|mormorò|chiese|gridò|pensò|borbottò)'
            rf'\s+{re.escape(w)}\b',
            re.IGNORECASE
        )
        attrib_hits = len(attrib_pattern.findall(text))

        total_hits = verb_hits + attrib_hits

        if total_hits >= 2:
            confirmed.add(w)
        elif total_hits >= 1 or count >= 3:
            probable.add(w)

    # ── Step 3: Always include titled names, compound names, special patterns ──
    forced = set()

    # Title + Name
    titled = re.findall(
        r'\b((?:Prof|Professor|Dott|Dottor|Don|Signor|Signora|Ing|Ingegnere|'
        r'Mr|Mrs|Ms|Dr|Sir|Lord|Lady|Captain|General|King|Queen|Prince|Princess)'
        r'\.?\s+[A-ZÀ-Ú][a-zà-ú]+)\b', text
    )
    for t in titled:
        forced.add(t)
        # Also add the bare name (e.g. "Prof Surname" -> also add "Surname")
        bare = t.split()[-1]
        forced.add(bare)

    # Two-word names recurring 2+ times
    two_word = re.findall(r'\b([A-ZÀ-Ú][a-zà-ú]+\s+[A-ZÀ-Ú][a-zà-ú]+)\b', text)
    tw_counts = {}
    for tw in two_word:
        tw_counts[tw] = tw_counts.get(tw, 0) + 1
    for tw, c in tw_counts.items():
        parts = tw.split()
        if c >= 2 and not all(p in STOP for p in parts):
            forced.add(tw)

    # Color nicknames
    color_nicks = re.findall(
        r'\b([A-ZÀ-Ú][a-zà-ú]+\s+(?:Rossa|Rosso|Nera|Nero|Bianca|Bianco|'
        r'Verde|Blu|Gialla|Giallo|Viola))\b', text
    )
    for cn in color_nicks:
        forced.add(cn)

    # Apostrophe names
    apos = re.findall(r"\b([A-ZÀ-Ú]'[A-ZÀ-Ú]?[a-zà-ú]+)\b", text)
    for a in apos:
        forced.add(a)

    # Known fictional characters — only include if they appear AS subjects
    # doing things, not as a simile / metaphor. Patterns like "come Goku"
    # ("like Goku"), "saldo come quello tra Goku e Gohan", "as strong as
    # Goku" should NOT promote Goku into the cast — the story merely
    # references the figure rhetorically.
    fictional = re.findall(
        r'\b(Goku|Vegeta|Broly|Piccolo|Gohan|Naruto|Sasuke|Batman|Superman|'
        r'Godzilla|Thanos|Hulk|Spider[- ]?Man|Wolverine|Frieza|Cell|Gogeta)\b',
        text, re.IGNORECASE
    )
    metaphor_markers = (
        # Italian similes
        "come ", "quello tra ", "quello di ", "come quello", "tra ", "stile ",
        "alla maniera di ", "alla goku", "alla vegeta",
        # English similes
        "like ", "as ", "such as ", "in the style of ",
    )
    for f in fictional:
        nm = f.title()
        # Search every occurrence; promote only if at least one occurrence
        # is NOT preceded by a simile marker within the prior 24 chars.
        promoted = False
        for m in re.finditer(rf"\b{re.escape(f)}\b", text, re.IGNORECASE):
            window = text[max(0, m.start() - 24): m.start()].lower()
            if not any(window.endswith(mk) for mk in metaphor_markers):
                promoted = True
                break
        if promoted:
            forced.add(nm)

    # ── Place / location names should never be promoted to characters ─────
    # The bible build picks these up because they are capitalized proper
    # nouns; the location pipeline (Phase 3a) handles them separately.
    LOCATION_BLACKLIST = {
        # Common Italian towns / regions / countries. Extend as needed;
        # matching is case-insensitive.
        "Milano", "Roma", "Torino", "Napoli", "Italia",
        "Lombardia", "Sicilia", "Toscana", "Vaticano", "Europa",
    }
    forced -= LOCATION_BLACKLIST
    confirmed -= LOCATION_BLACKLIST
    probable -= LOCATION_BLACKLIST

    # ── Costume-reference guard ───────────────────────────────────────────
    # A name that appears ONLY in a costume / disguise reference — e.g.
    # "dressed like a named reference", "in costume da Batman", "dressed as Goku",
    # "travestito da Joker" — is not a character in the story, it's a
    # visual reference. Remove any candidate whose EVERY textual
    # occurrence sits inside one of these patterns.
    COSTUME_PATTERNS = (
        # Italian
        r"vestit[oaie]\s+(?:come|da|di)\s+",
        r"(?:indossa(?:va)?|mette(?:va)?|portav?a?)\s+(?:un\s+)?(?:costume|abito|vestito|maschera|travestimento)\s+(?:da|di|come)\s+",
        r"in\s+costume\s+(?:da|di|come)\s+",
        r"travestit[oaie]\s+(?:da|come|di)\s+",
        r"con\s+(?:il\s+|un\s+)?(?:costume|travestimento|vestito|abito)\s+(?:da|di|come)\s+",
        r"sembra(?:va)?\s+(?:un|una|uno)\s+",
        # English
        r"dressed\s+(?:as|like|up\s+as)\s+",
        r"disguised\s+(?:as|like)\s+",
        r"(?:wearing|wore|puts?\s+on)\s+(?:a\s+)?(?:costume|outfit|disguise)\s+(?:as|like|of)\s+",
        r"in\s+a\s+(?:costume|outfit)\s+(?:as|like|of)\s+",
    )
    _costume_re = re.compile("(?:" + "|".join(COSTUME_PATTERNS) + ")", re.IGNORECASE)

    def _is_costume_only(name: str) -> bool:
        """True iff EVERY occurrence of `name` is preceded by a costume marker."""
        matches = list(re.finditer(rf"\b{re.escape(name)}\b", text, re.IGNORECASE))
        if not matches:
            return False
        for m in matches:
            # Look back up to 64 chars for a costume marker that ends at m.start()
            window = text[max(0, m.start() - 64): m.start()]
            if not _costume_re.search(window):
                return False  # At least one non-costume occurrence → real char
        return True

    costume_only_drops = set()
    for candidate in list(confirmed | probable | forced):
        if _is_costume_only(candidate):
            costume_only_drops.add(candidate)
    if costume_only_drops:
        print(f"[character_bible] costume-only candidates dropped: "
              f"{sorted(costume_only_drops)}")
    confirmed -= costume_only_drops
    probable -= costume_only_drops
    forced -= costume_only_drops

    # ── Combine and clean ──
    all_names = confirmed | probable | forced
    clean = set(n for n in all_names if n not in STOP and len(n) > 2
                and not all(p in STOP for p in n.split()))
    clean -= LOCATION_BLACKLIST

    # Protect surnames extracted from titled names (Prof Surname -> keep "Surname")
    protected_surnames = set()
    for name in forced:
        parts = name.split()
        if len(parts) == 2 and parts[0] in {
            "Prof", "Professor", "Professore", "Dott", "Dottor", "Don",
            "Signor", "Signora", "Ing", "Ingegnere", "Ingegner",
            "Mr", "Mrs", "Ms", "Dr", "Sir", "Lord", "Lady",
        }:
            protected_surnames.add(parts[1])

    # Remove fragments that are parts of compound names
    # Keep ONLY if confirmed (verb evidence) OR protected surname
    compounds = [n for n in clean if " " in n]
    fragments_to_remove = set()
    for compound in compounds:
        for part in compound.split():
            if (part in clean and part not in confirmed
                    and part not in protected_surnames):
                fragments_to_remove.add(part)
    clean -= fragments_to_remove

    # Remove bare titles and non-character noise
    non_character = {"Prof", "Professore", "Ingegner", "Ingegnere", "Maestro"}
    clean -= non_character

    final = sorted(clean)
    print(f"[character_bible] Extracted {len(final)} character candidates "
          f"(confirmed={len(confirmed)}, probable={len(probable)}, forced={len(forced)})")
    print(f"[character_bible] Names: {final}")
    return final


async def build_character_bible(
    text: str,
    title: str,
    tier: str,
    openai_api_key: str,
) -> dict:
    """
    Analyse the full book text and return a character bible dict.
    Pre-extracts character name candidates via regex and passes them as hints.
    """
    import re
    model = BIBLE_MODELS.get(tier, "gpt-4o")

    # ── Pre-extract character name candidates from full text ──────────────
    # This catches names the LLM might skip in sampled text
    name_hints = _extract_name_candidates(text)
    hints_block = ""
    if name_hints:
        hints_block = (
            "\n\nCHARACTER NAME HINTS (found by scanning the full text — "
            "include ALL of these in your output, even if they appear only once):\n"
            + ", ".join(name_hints)
            + "\n\nYou MUST create an entry for each of these names."
        )

    # Strategic sampling
    text_len = len(text)
    if text_len <= 20000:
        sample = text
    else:
        chunks = []
        chunks.append(text[:5000])
        step = max(4000, text_len // 14)
        for pos in range(step, text_len - 4000, step):
            chunk = text[pos:pos + 3000]
            chunks.append(chunk)
        chunks.append(text[-4000:])
        sample = "\n\n[...section break...]\n\n".join(chunks)
        if len(sample) > 40000:
            sample = sample[:40000]

    user_prompt = f"""Title: {title}

--- BEGIN TEXT SAMPLE (multiple sections from throughout the book) ---
{sample}
--- END TEXT SAMPLE ---
{hints_block}

Extract EVERY character. Include ALL names from the hints list above.
Also detect the language this book is written in.
Output only valid JSON."""

    data = await _post_openai_json_with_retry(
        openai_api_key=openai_api_key,
        url="https://api.openai.com/v1/chat/completions",
        timeout_s=240,
        error_context="build-character-bible",
        json_payload={
            "model": model,
            "temperature": 0.2,
            "max_tokens": 12000,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": BIBLE_SYSTEM},
                {"role": "user",   "content": user_prompt},
            ],
        },
    )

    raw = data["choices"][0]["message"]["content"].strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.rsplit("```", 1)[0].strip()

    bible = json.loads(raw)
    bible.setdefault("characters", {})
    bible.setdefault("color_palette_notes", "")
    bible.setdefault("world_visual_notes", "")
    bible.setdefault("book_language", "en")

    # ── VALIDATION: every hinted name MUST be in the bible ──
    # If LLM skipped any, force-add them with placeholder descriptions
    bible_names_lower = {n.lower() for n in bible["characters"].keys()}
    bible_aliases_lower = set()
    for desc in bible["characters"].values():
        for alias in desc.get("aliases", []):
            bible_aliases_lower.add(alias.lower())

    missing_hints = []
    for hint in name_hints:
        hint_lower = hint.lower()
        # Skip if already present (as name or alias)
        if hint_lower in bible_names_lower or hint_lower in bible_aliases_lower:
            continue
        # Skip if it's a substring of an existing name (e.g. "Surname" in "Professor Surname")
        already_covered = False
        for existing_lower in bible_names_lower | bible_aliases_lower:
            if hint_lower in existing_lower or existing_lower in hint_lower:
                already_covered = True
                break
        if not already_covered:
            missing_hints.append(hint)

    if missing_hints:
        print(f"[character_bible] LLM missed {len(missing_hints)} hinted characters, force-adding: {missing_hints}")
        for name in missing_hints:
            bible["characters"][name] = {
                "presence": "active",
                "aliases": [],
                "based_on": None,
                "age_appearance": "unspecified",
                "gender_presentation": "unspecified",
                "hair": "",
                "eyes": "",
                "build": "",
                "skin": "",
                "signature_outfit": "",
                "distinctive_features": "",
                "expression_default": "",
                "voice_visual_cue": "",
                "transformations": {},
            }

    # ALL active characters are presented for user customization.
    for name, desc in bible.get("characters", {}).items():
        desc.setdefault("aliases", [])
        desc.setdefault("based_on", None)
        if desc.get("presence") in ("mentioned", "background"):
            desc["needs_customization"] = False
            desc["vague_fields"] = []
            continue
        vague_fields = []
        for field in ["hair", "eyes", "build", "skin", "signature_outfit", "distinctive_features"]:
            val = desc.get(field, "")
            if not val or any(kw in val.lower() for kw in [
                "unspecified", "unknown", "not described", "not mentioned",
                "generic", "typical", "average", "normal", "standard",
            ]):
                vague_fields.append(field)
        desc["needs_customization"] = True
        desc["vague_fields"] = vague_fields

    return bible


def merge_user_customizations(bible: dict, customizations: dict) -> dict:
    """
    Merge user-provided character customizations into the bible.
    Can also ADD new characters that the AI didn't detect.
    customizations: {character_name: {field: value, ...}}
    """
    bible.setdefault("characters", {})
    for name, overrides in customizations.items():
        if name not in bible["characters"]:
            # NEW character added by user
            bible["characters"][name] = {
                "presence": overrides.get("presence", "active"),
                "aliases": overrides.get("aliases", []),
                "based_on": overrides.get("based_on"),
                "age_appearance": "",
                "gender_presentation": "",
                "hair": "",
                "eyes": "",
                "build": "",
                "skin": "",
                "signature_outfit": "",
                "distinctive_features": "",
                "expression_default": "",
                "voice_visual_cue": "",
                "transformations": {},
                "user_added": True,
            }
        for field, value in overrides.items():
            if value and isinstance(value, str) and value.strip():
                bible["characters"][name][field] = value.strip()
        bible["characters"][name]["needs_customization"] = False
        bible["characters"][name]["vague_fields"] = []
    return bible


async def generate_character_sheets(
    bible: dict,
    style: str,
    openai_api_key: str,
    only_names: set[str] | None = None,
) -> dict[str, bytes]:
    """
    Generate one reference portrait per character using gpt-image-1.5.
    - Default: ACTIVE characters only (skip mentioned/background)
    - If only_names provided: generate only those names (regardless of presence)
    Returns {character_name: png_bytes}.
    """
    style_desc = STYLE_DESCS.get(style, STYLE_DESCS["manga"])
    sheets: dict[str, bytes] = {}
    selected = set(only_names or [])

    for name, desc in bible.get("characters", {}).items():
        if selected and name not in selected:
            continue
        presence = desc.get("presence", "active")
        if not selected and presence in ("mentioned", "background"):
            print(f"[character_bible] Skipping sheet for {name} (presence: {presence})")
            continue

        # If character is based on a known fictional character, inject that reference
        based_on = desc.get("based_on")
        reference_note = ""
        if based_on:
            reference_note = (
                f"\n\nCRITICAL: This character is based on {based_on}. "
                f"Draw them with the CANONICAL appearance of {based_on} "
                f"(skin color, body type, clothing, all features) "
                f"unless overridden by the fields above."
            )

        prompt = PORTRAIT_PROMPT_TEMPLATE.format(
            name=name,
            style=style,
            age=desc.get("age_appearance", "unspecified age"),
            gender=desc.get("gender_presentation", "unspecified"),
            hair=desc.get("hair", "unspecified hair"),
            eyes=desc.get("eyes", "unspecified eyes"),
            build=desc.get("build", "average build"),
            skin=desc.get("skin", "unspecified skin tone"),
            outfit=desc.get("signature_outfit", "casual clothing"),
            features=desc.get("distinctive_features", "none"),
            expression=desc.get("expression_default", "neutral"),
            style_desc=style_desc,
        ) + reference_note

        try:
            data = await _post_openai_json_with_retry(
                openai_api_key=openai_api_key,
                url="https://api.openai.com/v1/images/generations",
                timeout_s=180,
                error_context=f"character-sheet:{name}",
                json_payload={
                    "model":         "gpt-image-1.5",
                    "prompt":        prompt,
                    "size":          "1024x1536",
                    "quality":       "low",      # low quality is fine for ref sheets
                    "output_format": "png",
                    "n":             1,
                },
            )

            item = data["data"][0]
            if "b64_json" in item and item["b64_json"]:
                sheets[name] = base64.b64decode(item["b64_json"])
            elif "url" in item:
                async with httpx.AsyncClient(timeout=60) as dl:
                    r = await dl.get(item["url"])
                    sheets[name] = r.content

            print(f"[character_bible] Generated reference sheet for: {name}")
        except Exception as e:
            print(f"[character_bible] Failed to generate sheet for {name}: {e}")
            # Retry with simplified prompt (strip potentially problematic content)
            try:
                simple_prompt = (
                    f"Character reference sheet, {style} style. "
                    f"Single character portrait on white background. "
                    f"{desc.get('gender_presentation', 'person')}, "
                    f"{desc.get('age_appearance', 'adult')}, "
                    f"hair: {desc.get('hair', 'dark hair')}, "
                    f"outfit: {desc.get('signature_outfit', 'casual clothes')}. "
                    f"Full body, neutral pose. No text in image."
                )
                data = await _post_openai_json_with_retry(
                    openai_api_key=openai_api_key,
                    url="https://api.openai.com/v1/images/generations",
                    timeout_s=180,
                    error_context=f"character-sheet-retry:{name}",
                    json_payload={
                        "model":         "gpt-image-1.5",
                        "prompt":        simple_prompt,
                        "size":          "1024x1536",
                        "quality":       "low",
                        "output_format": "png",
                        "n":             1,
                    },
                )
                item = data["data"][0]
                if "b64_json" in item and item["b64_json"]:
                    sheets[name] = base64.b64decode(item["b64_json"])
                elif "url" in item:
                    async with httpx.AsyncClient(timeout=60) as dl:
                        r = await dl.get(item["url"])
                        sheets[name] = r.content
                print(f"[character_bible] Retry succeeded for: {name}")
            except Exception as e2:
                print(f"[character_bible] Retry also failed for {name}: {e2}")

    return sheets


def get_character_prompt_block(
    character_name: str,
    bible: dict,
    state: str = "default",
) -> str:
    """
    Return character description for an image prompt.
    Handles aliases, based_on references, and transformation states.
    """
    chars = bible.get("characters", {})

    # Resolve aliases: if character_name isn't a direct key, check aliases
    if character_name not in chars:
        for name, desc in chars.items():
            if character_name in desc.get("aliases", []):
                character_name = name  # use primary name
                break
    if character_name not in chars:
        return character_name

    c = chars[character_name]

    # Check for transformation state
    if state and state != "default":
        transforms = c.get("transformations", {})
        if state in transforms:
            t = transforms[state]
            return f"{character_name} [{state}]: {t.get('visual', character_name)}"

    # Default appearance — emphasize SKIN and HAIR first (most-drifted features)
    skin = c.get("skin", "")
    hair = c.get("hair", "")
    based_on = c.get("based_on")

    parts = [character_name]
    if based_on:
        parts.append(f"(based on {based_on} — use canonical appearance)")
    if skin:
        parts.append(f"SKIN: {skin}")  # uppercase for emphasis
    if hair:
        parts.append(f"HAIR: {hair}")  # uppercase for emphasis
    parts.extend([
        c.get("age_appearance", ""),
        c.get("gender_presentation", ""),
        c.get("eyes", ""),
        c.get("build", ""),
        f"wearing {c['signature_outfit']}" if c.get("signature_outfit") else "",
        c.get("distinctive_features", ""),
    ])
    return ", ".join(p for p in parts if p)


def get_world_prompt_block(bible: dict) -> str:
    """Return world visual notes for background consistency."""
    notes = []
    if bible.get("color_palette_notes"):
        notes.append(bible["color_palette_notes"])
    if bible.get("world_visual_notes"):
        notes.append(bible["world_visual_notes"])
    return ". ".join(notes)


# ── Phase 3a: Location bible + reference sheets ──────────────────────────────
# Mirrors the character pipeline. Locations are extracted from the same source
# text and rendered as character-less background sheets that get fed back to
# Seedream alongside character sheets so environments stay consistent panel
# to panel.
LOCATION_SYSTEM = """
You are a manga background designer. Read the provided book text and extract
EVERY distinct LOCATION that visually appears in scenes. These will be used
as background reference images to keep environments consistent across panels.

Output ONLY valid JSON with this exact schema — no preamble, no markdown:
{
  "locations": {
    "LocationName": {
      "presence":              "active | mentioned",
      "aliases":               ["other names this place is called in the text"],
      "category":              "interior | exterior | transition | abstract",
      "macro_env":             "inside | outside | mixed",
      "micro_env":             "house_room | doorway | city_exterior | classroom | gym | rooftop | forest | etc.",
      "setting_summary":       "one-sentence concrete description of what is visible",
      "key_visual_elements":   "specific architecture, props, lighting, atmosphere, colors that recur",
      "lighting_default":      "natural day | overcast | sunset | night | fluorescent | candle | firelight",
      "weather_or_mood":       "clear | rain | fog | smoke | tense | warm | cold",
      "scale":                 "tight close space | medium room | wide vista"
    }
  }
}

CRITICAL RULES:
- Group near-duplicates under ONE canonical name + aliases (e.g. "the
  protagonist's bedroom" and "the hero's room" are the SAME place).
- Use "mentioned" ONLY for locations referenced but never actually shown.
- "macro_env" must be inside | outside | mixed.
- "micro_env" should reuse the planner's vocabulary when it fits:
  house_room, doorway, kitchen, bathroom, hallway, classroom, gym, library,
  cafeteria, office, lab, rooftop, balcony, garden, street, alley,
  city_exterior, park, forest, mountain, beach, battlefield, vehicle_interior,
  abstract.
- Be specific: "Politecnico di Milano main entrance" beats "school".
- If the book is silent on visual details, INVENT consistent ones.
- Output ONLY the JSON object.
"""

LOCATION_SHEET_PROMPT_TEMPLATE = """Background reference sheet for {style} illustration.
LOCATION ONLY — {name}. ABSOLUTELY NO characters, NO people, NO silhouettes
in frame. Wide establishing shot of the empty space.

EXACT APPEARANCE — draw PRECISELY:
- Setting: {setting_summary}
- Category: {category} ({macro_env} / {micro_env})
- Key visual elements: {key_visual_elements}
- Lighting: {lighting_default}
- Mood / weather: {weather_or_mood}
- Scale: {scale}

Style: {style_desc}

CRITICAL:
- NO text, NO words, NO labels, NO readable signs anywhere in the image
- NO people, NO characters, NO silhouettes — this is an empty location
- This is a LOCATION MODEL SHEET — the definitive backdrop for this place
- Clean, well-lit, fully visible — drawn so future panels can match it
"""


async def build_location_bible(
    text: str,
    title: str,
    tier: str,
    openai_api_key: str,
) -> dict:
    """
    Extract canonical locations from the chapter/book text. Returns
    {"locations": {...}}. Callers merge the returned dict into the main bible.

    Uses the same sampling strategy as build_character_bible so the cost is
    one ~6k-token GPT-4o call per project.
    """
    model = BIBLE_MODELS.get(tier, "gpt-4o")

    text_len = len(text)
    if text_len <= 20000:
        sample = text
    else:
        chunks = [text[:5000]]
        step = max(4000, text_len // 14)
        for pos in range(step, text_len - 4000, step):
            chunks.append(text[pos:pos + 3000])
        chunks.append(text[-4000:])
        sample = "\n\n[...section break...]\n\n".join(chunks)
        if len(sample) > 40000:
            sample = sample[:40000]

    user_prompt = f"""Title: {title}

--- BEGIN TEXT SAMPLE (multiple sections from throughout the book) ---
{sample}
--- END TEXT SAMPLE ---

Extract EVERY distinct visible LOCATION. Group near-duplicates under one
canonical name with aliases. Output only valid JSON with the locations schema."""

    data = await _post_openai_json_with_retry(
        openai_api_key=openai_api_key,
        url="https://api.openai.com/v1/chat/completions",
        timeout_s=240,
        error_context="build-location-bible",
        json_payload={
            "model": model,
            "temperature": 0.2,
            "max_tokens": 6000,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": LOCATION_SYSTEM},
                {"role": "user",   "content": user_prompt},
            ],
        },
    )

    raw = data["choices"][0]["message"]["content"].strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.rsplit("```", 1)[0].strip()

    parsed = json.loads(raw)
    locations = parsed.get("locations") or {}

    for name, desc in list(locations.items()):
        if not isinstance(desc, dict):
            del locations[name]
            continue
        desc.setdefault("presence", "active")
        desc.setdefault("aliases", [])
        desc.setdefault("category", "interior")
        desc.setdefault("macro_env", "inside")
        desc.setdefault("micro_env", "")
        desc.setdefault("setting_summary", "")
        desc.setdefault("key_visual_elements", "")
        desc.setdefault("lighting_default", "natural light")
        desc.setdefault("weather_or_mood", "neutral")
        desc.setdefault("scale", "medium room")

    return {"locations": locations}


async def generate_location_sheets(
    bible: dict,
    style: str,
    openai_api_key: str,
    only_names: set[str] | None = None,
) -> dict[str, bytes]:
    """
    Generate one wide background reference per active location.
    Skips 'mentioned' locations. Returns {location_name: png_bytes}.
    Cost: ~$0.03-0.04 per sheet at gpt-image-1.5 low/medium.
    """
    style_desc = STYLE_DESCS.get(style, STYLE_DESCS["manga"])
    sheets: dict[str, bytes] = {}
    selected = set(only_names or [])

    for name, desc in (bible.get("locations") or {}).items():
        if selected and name not in selected:
            continue
        presence = desc.get("presence", "active")
        if not selected and presence == "mentioned":
            print(f"[character_bible] Skipping location sheet for {name} (presence: {presence})")
            continue

        prompt = LOCATION_SHEET_PROMPT_TEMPLATE.format(
            name=name,
            style=style,
            setting_summary=desc.get("setting_summary", "") or name,
            category=desc.get("category", "interior"),
            macro_env=desc.get("macro_env", "inside"),
            micro_env=desc.get("micro_env", ""),
            key_visual_elements=desc.get("key_visual_elements", "")
                or "consistent architecture and props",
            lighting_default=desc.get("lighting_default", "natural light"),
            weather_or_mood=desc.get("weather_or_mood", "neutral"),
            scale=desc.get("scale", "medium room"),
            style_desc=style_desc,
        )

        try:
            data = await _post_openai_json_with_retry(
                openai_api_key=openai_api_key,
                url="https://api.openai.com/v1/images/generations",
                timeout_s=180,
                error_context=f"location-sheet:{name}",
                json_payload={
                    "model":         "gpt-image-1.5",
                    "prompt":        prompt,
                    "size":          "1536x1024",   # wide aspect for backdrops
                    "quality":       "low",
                    "output_format": "png",
                    "n":             1,
                },
            )
            item = data["data"][0]
            if "b64_json" in item and item["b64_json"]:
                sheets[name] = base64.b64decode(item["b64_json"])
            elif "url" in item:
                async with httpx.AsyncClient(timeout=60) as dl:
                    r = await dl.get(item["url"])
                    sheets[name] = r.content
            print(f"[character_bible] Generated location sheet for: {name}")
        except Exception as e:
            print(f"[character_bible] Failed to generate location sheet for {name}: {e}")

    return sheets


async def convert_photo_to_character_sheet(
    photo_bytes: bytes,
    character_name: str,
    bible: dict,
    style: str,
    openai_api_key: str,
) -> bytes:
    """
    Convert a real photo into an anime/manga-style character reference sheet.
    Uses gpt-image-1.5 edits endpoint with the photo as input.
    The output preserves the person's face structure but in the target art style.
    """
    from PIL import Image as PILImage

    # Ensure photo is PNG and reasonable size
    img = PILImage.open(io.BytesIO(photo_bytes)).convert("RGB")
    if img.width > 1024 or img.height > 1536:
        img.thumbnail((1024, 1536), PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    photo_png = buf.getvalue()

    style_desc = STYLE_DESCS.get(style, STYLE_DESCS["manga"])

    # Get character details from bible if available
    char_data = bible.get("characters", {}).get(character_name, {})
    outfit = char_data.get("signature_outfit", "their usual clothing")
    hair = char_data.get("hair", "")
    features = char_data.get("distinctive_features", "")

    prompt = (
        f"Convert this photo into a {style} character reference sheet. "
        f"PRESERVE the person's facial features, face shape, and expression — "
        f"but render everything in {style_desc} style. "
        f"Character name: {character_name}. "
        f"Full body, standing pose, clean white background. "
    )
    if hair:
        prompt += f"Hair should be: {hair}. "
    if outfit:
        prompt += f"Wearing: {outfit}. "
    if features:
        prompt += f"Distinctive features: {features}. "
    prompt += "No text, no labels, no watermarks in the image."

    # Try edits endpoint first (best for photo transformation)
    try:
        files = [("image", ("photo.png", photo_png, "image/png"))]
        data = {
            "model":   "gpt-image-1.5",
            "prompt":  prompt,
            "size":    "1024x1536",
            "quality": "medium",
            "n":       "1",
        }
        result = await _post_openai_json_with_retry(
            openai_api_key=openai_api_key,
            url="https://api.openai.com/v1/images/edits",
            timeout_s=240,
            error_context=f"photo-to-sheet:{character_name}",
            data_payload=data,
            files_payload=files,
        )

        item = result["data"][0]
        if "b64_json" in item and item["b64_json"]:
            return base64.b64decode(item["b64_json"])
        elif "url" in item:
            async with httpx.AsyncClient(timeout=60) as dl:
                r = await dl.get(item["url"])
                return r.content
    except Exception as e:
        print(f"[character_bible] Photo edit failed for {character_name}: {e}")

    # Fallback: generate from description only (ignore photo)
    print(f"[character_bible] Falling back to text-only generation for {character_name}")
    fallback_prompt = PORTRAIT_PROMPT_TEMPLATE.format(
        name=character_name, style=style,
        age=char_data.get("age_appearance", "adult"),
        gender=char_data.get("gender_presentation", "person"),
        hair=hair or "dark hair",
        eyes=char_data.get("eyes", "dark eyes"),
        build=char_data.get("build", "average build"),
        skin=char_data.get("skin", "fair skin"),
        outfit=outfit,
        features=features or "none",
        expression=char_data.get("expression_default", "neutral"),
        style_desc=style_desc,
    )
    data = await _post_openai_json_with_retry(
        openai_api_key=openai_api_key,
        url="https://api.openai.com/v1/images/generations",
        timeout_s=180,
        error_context=f"photo-to-sheet-fallback:{character_name}",
        json_payload={
            "model": "gpt-image-1.5", "prompt": fallback_prompt,
            "size": "1024x1536", "quality": "low",
            "output_format": "png", "n": 1,
        },
    )
    item = data["data"][0]
    if "b64_json" in item and item["b64_json"]:
        return base64.b64decode(item["b64_json"])
    elif "url" in item:
        async with httpx.AsyncClient(timeout=60) as dl:
            r = await dl.get(item["url"])
            return r.content
    raise ValueError("Failed to generate character sheet")
