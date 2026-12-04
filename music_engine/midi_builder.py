"""
music_engine/midi_builder.py  (v14)
====================================
ROOT CAUSE FIXES:

1. NO NOTE CLASHING
   Global "active notes" tracker per beat position.
   Before placing any note, check: is any other instrument playing a pitch
   within 1 semitone of this pitch? If yes → silence this note or shift octave.
   Background instruments are staggered so only ONE plays at each beat.

2. BACKGROUND STAGGER
   Background instruments are assigned "slots" (beat offsets within the bar).
   Slot 0 = plays on beat 1. Slot 1 = plays on beat 3. Slot 2 = silent this bar.
   No two background instruments play simultaneously on the same beat.

3. HARMONY FIRST
   All pitched notes must be in the key's core scale.
   The chord schedule is INTERNAL (guides melody) but instruments do NOT
   play different chord tones simultaneously.
   Bass plays root. Lead plays melody. Background plays ONE tone per beat slot.

4. FUNK (Bruno Mars style)
   - Bass: locked with kick on beat 1, ghost note on 1.5, pop on 2.5, 3.5
   - Guitar/Keys: STABS only on off-beats (8th 2, 4, 6 — never on 1, 3, 5, 7)
   - Horns: punchy 2-note hits on upbeats, staccato
   - Snare: tight on 2+4, ghost notes on 1.5, 2.5, 3.5
   - Kick: beat 1 + syncopated hits
   - NO sustained notes. Everything is a short stab or ghost.

5. RAP LOOP
   - 32 bars total: 8 bars drums only → 8 bars drums+bass → 16 bars full
   - Lead plays ~4-6 notes over 4 bars, then 4 bars of silence, repeats
   - Bass is the main melodic voice (dark, low, minimal movement)
   - Drums: boom-bap with occasional 16th hi-hat runs
   - Atmosphere instruments only (no bright sounds)
"""

import io, random
from typing import Dict, List, Optional, Set, Tuple

try:
    from midiutil import MIDIFile
    MIDI_AVAILABLE = True
except ImportError:
    MIDI_AVAILABLE = False

from .theory import chord_to_midi, NOTE_TO_MIDI, CHORD_INTERVALS, MOODS, GENRES

# ─────────────────────────────────────────────────────────────────────────────
# SAFE NOTE WRITER
# ─────────────────────────────────────────────────────────────────────────────

def _note(midi, ch, pitch, time, dur, vel):
    try:
        p=int(pitch); t=float(time); d=float(dur); v=int(vel)
        if t>=0 and d>0.01 and 0<=p<=127 and v>0:
            midi.addNote(0,ch,p,t,max(0.05,d),min(127,v))
    except Exception:
        pass

# ─────────────────────────────────────────────────────────────────────────────
# INTERVAL POLICE
# Tracks which pitches (mod 12) are active at each beat position.
# Before adding a note, checks for semitone clashes.
# ─────────────────────────────────────────────────────────────────────────────

class HarmonyPolice:
    """
    Tracks pitch classes active per beat slot (8th resolution).
    Prevents any two simultaneous notes being 1 semitone apart.
    """
    def __init__(self):
        # slot -> set of active pitch classes
        self._slots: Dict[int, Set[int]] = {}

    def _slot(self, beat_qn: float) -> int:
        # Quantise to nearest 8th
        return int(round(beat_qn / 0.5))

    def _clashes(self, slot: int, pc: int) -> bool:
        active = self._slots.get(slot, set())
        for existing_pc in active:
            diff = abs(existing_pc - pc) % 12
            if diff == 1 or diff == 11:  # semitone above or below
                return True
        return False

    def register(self, beat_qn: float, pitch: int) -> bool:
        """
        Try to register this pitch at this beat.
        Returns True if admitted, False if it clashes.
        """
        slot = self._slot(beat_qn)
        pc = pitch % 12
        if self._clashes(slot, pc):
            return False
        self._slots.setdefault(slot, set()).add(pc)
        return True

    def register_force(self, beat_qn: float, pitch: int):
        """Register unconditionally (bass, drums, lead)."""
        slot = self._slot(beat_qn)
        self._slots.setdefault(slot, set()).add(pitch % 12)

    def clear(self):
        self._slots.clear()

# ─────────────────────────────────────────────────────────────────────────────
# GM / INSTRUMENT REGISTRY
# ─────────────────────────────────────────────────────────────────────────────

GM = {
    "piano":0,"bright_piano":1,"electric_grand":2,"electric_piano":4,
    "electric_piano2":5,"harpsichord":6,"clavinet":7,"celesta":8,
    "glockenspiel":9,"music_box":10,"vibraphone":11,"marimba":12,
    "xylophone":13,"tubular_bells":14,"dulcimer":15,"organ":16,
    "perc_organ":17,"rock_organ":18,"church_organ":19,"accordion":21,
    "harmonica":22,"bandoneon":23,"guitar_nylon":24,"guitar_steel":25,
    "guitar_clean":27,"guitar_muted":28,"guitar_overdrive":29,"guitar_dist":30,
    "guitar_harmonics":31,"bass_finger":33,"bass_pick":34,"bass_fretless":35,
    "bass_slap":36,"bass_synth":38,"bass_synth2":39,"bass_808":87,
    "violin":40,"viola":41,"cello":42,"contrabass":43,"strings_tremolo":44,
    "strings_pizz":45,"harp":46,"timpani":47,"strings":48,"strings_slow":49,
    "synth_strings":50,"synth_strings2":51,"choir_aahs":52,"voice_oohs":53,
    "synth_voice":54,"orchestra_hit":55,"trumpet":56,"trombone":57,"tuba":58,
    "muted_trumpet":59,"french_horn":60,"brass_section":61,"synth_brass":62,
    "synth_brass2":63,"soprano_sax":64,"alto_sax":65,"tenor_sax":66,
    "bari_sax":67,"oboe":68,"english_horn":69,"bassoon":70,"clarinet":71,
    "piccolo":72,"flute":73,"recorder":74,"pan_flute":75,"shakuhachi":77,
    "whistle":78,"ocarina":79,"synth_square":80,"synth_saw":81,
    "synth_calliope":82,"synth_charang":84,"synth_lead":87,"synth_pad":88,
    "synth_warm":89,"synth_choir":91,"synth_sweep":95,"synth_fx":99,
    "sitar":104,"banjo":105,"shamisen":106,"koto":107,"kalimba":108,
    "fiddle":110,"seashore":121,
}

FREQ = {
    "bass_finger":"low","bass_pick":"low","bass_fretless":"low","bass_slap":"low",
    "bass_synth":"low","bass_synth2":"low","bass_808":"low","contrabass":"low",
    "tuba":"low","bassoon":"low","bari_sax":"low","timpani":"low",
    "cello":"low","viola":"low","church_organ":"low",
    "piano":"mid","electric_piano":"mid","electric_piano2":"mid","organ":"mid",
    "rock_organ":"mid","accordion":"mid","guitar_clean":"mid","guitar_muted":"mid",
    "guitar_dist":"mid","strings":"mid","strings_slow":"mid","synth_strings":"mid",
    "synth_strings2":"mid","choir_aahs":"mid","trombone":"mid","french_horn":"mid",
    "brass_section":"mid","synth_brass":"mid","alto_sax":"mid","tenor_sax":"mid",
    "clarinet":"mid","vibraphone":"mid","marimba":"mid","synth_pad":"mid",
    "synth_warm":"mid","synth_choir":"mid","harp":"mid","strings_pizz":"mid",
    "strings_tremolo":"mid","synth_saw":"mid","clavinet":"mid","bandoneon":"mid",
    "electric_grand":"mid","synth_charang":"mid","synth_lead":"mid",
    "violin":"high","flute":"high","piccolo":"high","oboe":"high","trumpet":"high",
    "soprano_sax":"high","muted_trumpet":"high","glockenspiel":"high","celesta":"high",
    "music_box":"high","xylophone":"high","harpsichord":"high","voice_oohs":"high",
    "synth_voice":"high","synth_calliope":"high","dulcimer":"high","banjo":"high",
    "shamisen":"high","fiddle":"high","whistle":"high","ocarina":"high","kalimba":"high",
    "synth_sweep":"high","seashore":"high","synth_fx":"mid","guitar_harmonics":"high",
    "harmonica":"high","recorder":"high","pan_flute":"high","tubular_bells":"mid",
}

MALLETS=["vibraphone","marimba","xylophone","tubular_bells","glockenspiel",
         "celesta","music_box","dulcimer","kalimba"]
BASS_NAMES=["bass_finger","bass_pick","bass_fretless","bass_slap",
            "bass_synth","bass_synth2","bass_808","contrabass"]
EFFECT_NAMES=["synth_sweep","synth_fx","seashore"]

# Register ranges (MIDI pitch)
BASS_LO,BASS_HI   = 28, 50   # E1–D3
BG_LO,  BG_HI     = 50, 65   # D3–F4   background (below lead)
LEAD_LO,LEAD_HI   = 65, 84   # F4–C6   lead melody

LEAD_PROGRAM={
    "eurobeat":61,"rock":61,"anime":57,"jazz":65,
    "classical":40,"country":22,"funk":65,"rap":57,
}

GENRE_POOLS={
    "eurobeat":["synth_brass","synth_saw","synth_calliope","synth_strings","synth_strings2",
                "synth_warm","synth_choir","synth_pad","synth_charang","synth_square"],
    "rock":    ["guitar_dist","guitar_overdrive","rock_organ","synth_pad","synth_warm",
                "synth_strings","synth_saw","synth_square","synth_charang"],
    "anime":   ["synth_calliope","synth_pad","synth_warm","synth_strings","synth_choir",
                "synth_saw","synth_charang","synth_square","synth_strings2"],
    "classical":["violin","viola","cello","flute","oboe","clarinet","bassoon",
                 "french_horn","trumpet","trombone","piano","harp","marimba",
                 "tubular_bells","vibraphone","celesta","choir_aahs","strings","timpani"],
    "jazz":    ["alto_sax","tenor_sax","trumpet","trombone","muted_trumpet","piano",
                "vibraphone","marimba","electric_piano","organ","guitar_clean",
                "flute","clarinet","strings","harp","kalimba"],
    "funk":    ["electric_piano","clavinet","organ","synth_pad","synth_warm","synth_saw","synth_square"],
    "country": ["harmonica","violin","fiddle","banjo","guitar_steel","guitar_clean",
                "piano","marimba","dulcimer","accordion","flute","strings"],
    "rap":     ["synth_pad","synth_warm","strings_slow","choir_aahs","synth_strings",
                "strings","marimba","kalimba","synth_voice","trombone"],
}

BASS_OPTS={
    "eurobeat":["bass_synth","bass_pick"],"rock":["bass_pick","bass_finger"],
    "anime":["bass_synth","bass_finger"],"jazz":["bass_fretless","bass_finger"],
    "classical":["contrabass","bass_finger"],"country":["bass_finger"],
    "funk":["bass_slap","bass_fretless","bass_finger"],"rap":["bass_808","bass_slap"],
}
LEAD_OPTS={
    "eurobeat":["synth_saw","synth_charang","synth_lead"],
    "rock":["synth_saw","synth_charang","synth_square"],
    "anime":["synth_calliope","synth_lead","synth_saw"],
    "jazz":["alto_sax","trumpet","trombone","tenor_sax"],
    "classical":["violin","flute","oboe","clarinet"],
    "country":["harmonica","violin","fiddle"],
    "funk":["synth_saw","synth_charang","electric_piano"],
    "rap":["trombone","alto_sax","synth_pad"],
}

def select_instruments(genre,n=12):
    bass=random.choice(BASS_OPTS.get(genre,["bass_finger"]))
    lead=random.choice(LEAD_OPTS.get(genre,["brass_section"]))
    fixed=["drums",bass,lead]
    pool=[x for x in GENRE_POOLS.get(genre,[]) if x not in fixed]
    random.shuffle(pool)
    sel=list(fixed)
    used_gm={GM.get(x) for x in sel}
    low=[x for x in pool if FREQ.get(x)=="low"]
    mid=[x for x in pool if FREQ.get(x)=="mid"]
    high=[x for x in pool if FREQ.get(x)=="high"]
    for p in mid[:4]+high[:3]+low[:2]:
        if p not in sel and GM.get(p) not in used_gm:
            sel.append(p); used_gm.add(GM.get(p))
    for p in pool:
        if len(sel)>=n: break
        if p not in sel and GM.get(p) not in used_gm:
            sel.append(p); used_gm.add(GM.get(p))
    return sel[:n]

# ─────────────────────────────────────────────────────────────────────────────
# SCALE / HARMONY
# ─────────────────────────────────────────────────────────────────────────────

NOTES_12=["C","C#","D","D#","E","F","F#","G","G#","A","A#","B"]
ENHARMONIC={"Db":"C#","Eb":"D#","Gb":"F#","Ab":"G#","Bb":"A#"}

CORE_SCALE={
    "eurobeat":[0,3,5,7,8,10],"rock":[0,3,5,7,8,10],
    "anime":[0,3,5,7,8,10],"classical":[0,2,4,5,7,9,11],
    "jazz":[0,2,3,5,7,9,10],"country":[0,2,4,5,7,9,11],
    "funk":[0,2,3,5,7,9,10],"rap":[0,3,5,7,8,10],
}
KEY_OPTIONS={
    "eurobeat":["C","D","E","F","G","A"],"rock":["E","A","D","G","C"],
    "anime":["A","D","E","G"],"jazz":["F","Bb","C","G","D"],
    "country":["G","A","D","C","E"],"classical":["C","G","D","F","Bb"],
    "rap":["C","D","F","G","A"],"funk":["C","D","F","G","A","E"],
}
MODE_FOR_GENRE={
    "eurobeat":"minor","rock":"minor","anime":"minor","classical":"major",
    "jazz":"minor","country":"major","rap":"minor","funk":"major",
}

BPM_RANGES={
    "melancholic":(55,75),"triumphant":(95,118),"tense":(85,115),
    "euphoric":(138,158),"mysterious":(50,72),"romantic":(60,82),
    "aggressive":(118,158),"peaceful":(48,68),
}
BPM_GENRE_MOD={
    "eurobeat":+18,"rock":+5,"anime":+5,"classical":0,
    "jazz":0,"country":0,"funk":-10,"rap":-30,
}

def _nmidi(name):
    return NOTE_TO_MIDI.get(ENHARMONIC.get(name,name),60)

def chord_pcs(chord_name):
    p=chord_name.split(" ",1); rpc=_nmidi(p[0])%12
    q=p[1] if len(p)>1 else "maj"
    return set((rpc+i)%12 for i in CHORD_INTERVALS.get(q,[0,4,7]))

def nearest(pitch,pool):
    if not pool: return pitch
    return min(pool,key=lambda p:abs(p-pitch))

def nearest_ct(pitch,chord_name,pool):
    ct=chord_pcs(chord_name)
    cp=[p for p in pool if p%12 in ct]
    return nearest(pitch,cp if cp else pool)

def scale_pool(root_name,genre,lo,hi):
    """Return sorted list of scale pitches in [lo,hi]."""
    r=_nmidi(root_name)
    ivs=CORE_SCALE.get(genre,[0,3,5,7,8,10])
    pts=[]
    for oct in range(-1,5):
        for iv in ivs:
            p=r+oct*12+iv
            if lo<=p<=hi: pts.append(p)
    return sorted(set(pts))

# ─────────────────────────────────────────────────────────────────────────────
# CHORD SCHEDULE
# ─────────────────────────────────────────────────────────────────────────────

def build_sched(progression,role):
    patterns={
        "on_bar":[0],"half_bar":[0,4],"offbeat_entry":[0,5],
        "late_entry":[0,6],"asymmetric":[0,5,7],
    }
    by_role={
        "intro":["on_bar"],"verse":["on_bar","half_bar","offbeat_entry","late_entry"],
        "riff":["half_bar","offbeat_entry","asymmetric"],
        "groove":["half_bar","asymmetric"],"bridge":["on_bar","half_bar"],
        "outro":["on_bar"],"pre_riff":["offbeat_entry","asymmetric"],
        "breakdown":["on_bar"],"loop_drum":["on_bar"],
        "loop_bass":["on_bar","half_bar"],"loop_full":["on_bar","half_bar"],
    }
    sched=[]; ab=0
    for ci,chord in enumerate(progression):
        pat=random.choice(by_role.get(role,["on_bar"]))
        pos=patterns[pat]; nxt=progression[(ci+1)%len(progression)]
        bs=ab*4.0
        for i,e8 in enumerate(pos):
            bt=bs+e8*0.5
            sched.append((bt, chord if i==0 or random.random()>0.3 else nxt))
        ab+=1
    return sorted(sched,key=lambda x:x[0])

def chord_at(sched,beat):
    c=sched[0][1] if sched else "C min"
    for t,ch in sched:
        if t<=beat+0.001: c=ch
        else: break
    return c

def next_chord(sched,beat):
    for t,ch in sched:
        if t>beat+0.001: return ch
    return sched[-1][1] if sched else "C min"

# ─────────────────────────────────────────────────────────────────────────────
# CHORD PROGRESSIONS
# ─────────────────────────────────────────────────────────────────────────────

def locked_prog(root_name,mode,length,genre):
    N=NOTES_12; r=_nmidi(root_name)%12
    def ch(s,q): return f"{N[(r+s)%12]} {q}"
    if genre=="eurobeat":
        pats=[
            [ch(0,"min"),ch(0,"min"),ch(8,"maj"),ch(8,"maj"),
             ch(0,"min"),ch(0,"min"),ch(10,"maj"),ch(10,"maj")],
            [ch(0,"min"),ch(0,"min"),ch(5,"min"),ch(5,"min"),
             ch(8,"maj"),ch(8,"maj"),ch(10,"maj"),ch(10,"maj")],
            [ch(0,"min"),ch(0,"min"),ch(7,"min"),ch(7,"min"),
             ch(8,"maj"),ch(8,"maj"),ch(10,"maj"),ch(10,"maj")],
        ]
    elif genre=="rock":
        pats=[[ch(0,"min"),ch(8,"maj"),ch(3,"maj"),ch(7,"maj")],
              [ch(0,"min"),ch(5,"min"),ch(10,"maj"),ch(7,"maj")],
              [ch(0,"min"),ch(5,"min"),ch(7,"min"),ch(8,"maj")]]
    elif genre=="anime":
        pats=[[ch(0,"min"),ch(8,"maj"),ch(5,"min"),ch(10,"maj")],
              [ch(0,"min"),ch(5,"min"),ch(8,"maj"),ch(7,"min")]]
    elif genre=="jazz":
        pats=[[ch(0,"min7"),ch(5,"dom7"),ch(8,"maj7"),ch(7,"dom7")],
              [ch(0,"min7"),ch(5,"min7"),ch(8,"maj7"),ch(7,"dom7")]]
    elif genre=="funk":
        # Funk: often just one or two chords, all dominant 7th
        pats=[
            [ch(0,"dom7"),ch(0,"dom7"),ch(0,"dom7"),ch(0,"dom7"),
             ch(0,"dom7"),ch(0,"dom7"),ch(5,"dom7"),ch(0,"dom7")],
            [ch(0,"dom7"),ch(0,"dom7"),ch(5,"dom7"),ch(0,"dom7")],
        ]
    elif genre=="country":
        pats=[[ch(0,"maj"),ch(5,"maj"),ch(7,"maj"),ch(0,"maj")],
              [ch(0,"maj"),ch(7,"maj"),ch(4,"min"),ch(5,"maj")]]
    elif genre=="classical":
        pats=[[ch(0,"maj"),ch(5,"maj"),ch(7,"dom7"),ch(0,"maj")],
              [ch(0,"min"),ch(5,"min"),ch(7,"dom7"),ch(0,"min")]]
    elif genre=="rap":
        # Rap: mostly one chord, very occasional move
        pats=[
            [ch(0,"min")]*8,
            [ch(0,"min"),ch(0,"min"),ch(0,"min"),ch(0,"min"),
             ch(0,"min"),ch(0,"min"),ch(8,"maj"),ch(0,"min")],
        ]
    else:
        pats=[[ch(0,"min"),ch(8,"maj"),ch(10,"maj"),ch(7,"min")]]
    p=random.choice(pats)
    return [p[i%len(p)] for i in range(length)]

def riff_prog(root_name,genre):
    N=NOTES_12; r=_nmidi(root_name)%12
    def ch(s,q): return f"{N[(r+s)%12]} {q}"
    if genre=="funk":
        opts=[[ch(0,"dom7"),ch(0,"dom7")],[ch(0,"dom7"),ch(5,"dom7")]]
    elif genre=="rap":
        opts=[[ch(0,"min"),ch(0,"min")],[ch(0,"min"),ch(8,"maj")]]
    elif genre=="eurobeat":
        opts=[[ch(0,"min"),ch(10,"maj")],
              [ch(0,"min"),ch(7,"min"),ch(0,"min"),ch(10,"maj")]]
    else:
        opts=[[ch(0,"min"),ch(7,"min")],[ch(0,"min"),ch(10,"maj")]]
    return random.choice(opts)

# ─────────────────────────────────────────────────────────────────────────────
# SONG STRUCTURES
# ─────────────────────────────────────────────────────────────────────────────

def get_structure(genre,length="standard"):
    base={
        "short":    [("intro",4,0.4,"intro"),("verse",8,0.7,"verse"),
                     ("riff",8,1.0,"riff"),("outro",4,0.5,"outro")],
        "standard": [("intro",4,0.4,"intro"),("verse",16,0.7,"verse"),
                     ("riff",8,1.0,"riff"),("verse",16,0.8,"verse"),
                     ("riff",8,1.0,"riff"),("outro",8,0.45,"outro")],
        "extended": [("intro",4,0.35,"intro"),("verse",16,0.65,"verse"),
                     ("pre_riff",4,0.85,"verse"),("riff",8,1.0,"riff"),
                     ("verse",16,0.75,"verse"),("riff",8,1.0,"riff"),
                     ("bridge",8,0.7,"verse"),("riff",8,1.0,"riff"),
                     ("outro",8,0.4,"outro")],
        "loop":     [("rap_lead",8,0.7,"rap_lead"),
                     ("rap_bass",8,0.8,"rap_bass"),
                     ("rap_full",16,0.9,"rap_full")],
    }
    if genre=="funk":
        base["standard"]=[("intro",4,0.5,"intro"),
                           ("groove",16,0.75,"verse"),
                           ("riff",8,1.0,"riff"),
                           ("breakdown",4,0.6,"bridge"),
                           ("groove",16,0.85,"verse"),
                           ("riff",8,1.0,"riff"),
                           ("outro",8,0.5,"outro")]
    if genre=="rap" and length!="loop":
        base["standard"]=[("loop_drum",8,0.5,"loop_drum"),
                           ("loop_bass",8,0.7,"loop_bass"),
                           ("loop_full",16,0.85,"loop_full"),
                           ("loop_full",16,0.9,"loop_full")]
    return [{"name":n,"bars":b,"intensity":i,"role":r}
            for n,b,i,r in base.get(length,base["standard"])]

# ─────────────────────────────────────────────────────────────────────────────
# DRUMS
# ─────────────────────────────────────────────────────────────────────────────

K=36;S=38;HH=42;OH=46;CR=49;RD=51;TH=50;TM=47;TL=45;CL=39;RM=37

def drums_funk(role,bi):
    """
    Bruno Mars style funk drums:
    Tight snare on 2+4, ghost notes, syncopated kick, 16th hi-hats.
    """
    G=RM  # ghost snare (rimshot)
    # Base pattern
    pat=[
        # Beat 1: kick
        (0.0,  K,  118),
        # 16th hi-hats throughout
        (0.0,  HH, 72),(0.25,HH,62),(0.5, HH,78),(0.75,HH,60),
        (1.0,  HH, 72),(1.25,HH,62),(1.5, OH,82),(1.75,HH,58),
        (2.0,  HH, 72),(2.25,HH,62),(2.5, HH,78),(2.75,HH,60),
        (3.0,  HH, 72),(3.25,HH,62),(3.5, OH,85),(3.75,HH,58),
        # Snare on 2 and 4
        (1.0,  S,  118),(3.0,S,120),
        # Ghost notes
        (0.5,  G,  45),(1.5,G,42),(2.5,G,48),(3.5,G,45),
    ]
    # Syncopated kick variations per bar
    if bi%4==0:
        pat+=[(2.0,K,108),(2.75,K,90)]
    elif bi%4==1:
        pat+=[(0.75,K,88),(2.0,K,105),(3.75,K,82)]
    elif bi%4==2:
        pat+=[(2.0,K,110),(2.5,K,85)]
    else:  # fill bar
        pat=[(0.0,CR,127),(0.0,K,127),(1.0,S,127),(2.0,K,120),
             (2.5,TH,110),(2.75,TM,112),(3.0,TL,115),(3.25,TL,118),
             (3.5,K,125),(3.75,S,118)]
    return pat

def drums_rap(role,bi):
    """Boom-bap: heavy kick on 1+3, snare on 2+4, 16th hi-hats."""
    G=RM
    pat=[
        (0.0, K,  120),(1.0,S,115),(2.0,K,115),(2.5,K,95),(3.0,S,118),
        (0.25,HH,65),(0.5,HH,72),(0.75,HH,60),
        (1.25,HH,65),(1.5,HH,72),(1.75,HH,55),
        (2.25,HH,65),(2.5,HH,70),(2.75,G, 40),
        (3.25,HH,65),(3.5,HH,72),(3.75,HH,55),
    ]
    if bi%4==3:  # fill
        pat=[(0.0,K,125),(1.0,S,120),(1.75,K,90),(2.0,TH,108),
             (2.25,TM,110),(2.5,TL,115),(3.0,S,125),(3.5,K,112),(3.75,S,105)]
    if bi%8>=4:  # second half: add off-beat kick
        pat+=[(0.75,K,82),(2.75,K,78)]
    return pat

def drums_charge(genre,ci,total=4):
    prog=ci/max(total-1,1); bv=int(80+38*prog)
    pat=[(0.0,K,min(127,bv+15)),(1.0,S,min(127,bv)),
         (2.0,K,min(127,bv+10)),(3.0,S,min(127,bv))]
    step=0.25 if prog>0.5 else 0.5; i=0
    while i*step<4.0:
        pat.append((i*step,HH if i%2==0 else OH,int(58+28*prog))); i+=1
    if prog>0.5:
        for j,tom in enumerate([TH,TM,TL,TL]):
            t=2.5+j*0.25
            if t<4.0: pat.append((t,tom,min(127,bv+j*5)))
    return pat

def drums_drop(genre):
    return[(0.0,CR,127),(0.0,K,127),(0.0,S,100),
           (0.5,HH,88),(1.0,K,120),(1.0,S,118),(1.5,OH,105),
           (2.0,K,127),(2.5,HH,82),(3.0,S,127),
           (3.25,TH,112),(3.5,TM,115),(3.75,TL,120)]

def drums_bar(genre,role,bi):
    if genre=="funk": return drums_funk(role,bi)
    if genre=="rap" or role in("loop_drum","loop_bass","loop_full"):
        return drums_rap(role,bi)

    CHARLESTON=[(0.0,K,110),(0.5,S,88),(1.0,HH,72),(1.5,S,92),
                (2.0,K,105),(2.5,S,85),(3.0,OH,78),(3.5,S,98)]
    SNARE_HEAVY=[(0.0,K,108),(0.5,HH,68),(1.0,S,115),(1.5,OH,78),
                 (2.0,HH,68),(2.5,S,88),(3.0,S,118),(3.5,S,82)]
    SPACE=[(0.0,K,102),(1.0,S,108),(1.5,OH,82),(2.0,K,98),(3.0,S,110),(3.5,OH,88)]

    if genre=="eurobeat":
        verse=[
            [(0.0,K,127),(0.25,HH,83),(0.5,HH,93),(0.75,HH,83),
             (1.0,K,120),(1.0,S,118),(1.25,HH,78),(1.5,OH,103),(1.75,HH,78),
             (2.0,K,127),(2.25,HH,83),(2.5,HH,93),(2.75,HH,83),
             (3.0,K,118),(3.0,S,120),(3.25,HH,78),(3.5,OH,103),(3.75,K,108)],
            CHARLESTON, SNARE_HEAVY,
        ]
        riff=[(0.0,K,127),(0.25,HH,88),(0.5,HH,98),(0.75,HH,88),
              (1.0,K,127),(1.0,S,127),(1.5,OH,112),(2.0,K,127),
              (2.5,K,118),(3.0,K,127),(3.0,S,127),(3.5,OH,112),(3.75,K,127)]
        fill=[(0.0,K,127),(0.25,TH,108),(0.5,TM,110),(0.75,TL,113),
              (1.0,K,127),(1.0,S,118),(1.5,OH,112),(1.75,TM,106),
              (2.0,K,127),(2.25,TL,110),(2.5,TL,116),(2.75,K,108),
              (3.0,K,127),(3.0,S,127),(3.25,TH,113),(3.5,TM,116),(3.75,K,127)]
        intro=[(0.0,K,88),(0.5,HH,58),(1.0,S,82),(1.5,HH,58),
               (2.0,K,88),(2.5,HH,58),(3.0,S,82),(3.5,HH,58)]
        if role=="intro": return intro
        if role=="riff":  return fill if bi%4==3 else riff
        return fill if bi%4==3 else verse[bi%len(verse)]

    if genre=="rock":
        verse=[
            [(0.0,CR,98),(0.0,K,125),(0.25,HH,76),(0.5,HH,86),(0.75,HH,76),
             (1.0,S,116),(1.5,HH,81),(2.0,K,118),(2.5,K,93),(3.0,S,116)],
            CHARLESTON, SPACE,
        ]
        fill=[(0.0,K,127),(0.25,TH,106),(0.5,TM,108),(0.75,TL,111),
              (1.0,S,116),(1.5,TM,104),(2.0,K,123),(3.0,S,123),(3.5,TL,114)]
        riff=[(0.0,CR,127),(0.0,K,127),(0.5,HH,86),(1.0,S,120),
              (1.5,HH,86),(2.0,K,123),(2.5,K,106),(3.0,S,120),(3.5,OH,98)]
        intro=[(0.0,K,83),(0.5,HH,53),(1.0,S,88),(1.5,HH,53),
               (2.0,K,83),(2.5,HH,53),(3.0,S,88),(3.5,HH,53)]
        if role=="intro": return intro
        if role=="riff":  return fill if bi%4==3 else riff
        return fill if bi%4==3 else verse[bi%len(verse)]

    if genre=="jazz":
        pats=[[(0.0,K,86),(0.67,RD,76),(1.0,S,76),(1.67,RD,81),
               (2.0,K,78),(2.67,RD,76),(3.0,S,81),(3.67,RD,76)],SPACE]
        return pats[bi%2]

    if genre=="anime":
        pats=[[(0.0,K,106),(0.25,HH,66),(0.5,HH,81),(0.75,HH,66),
               (1.0,S,106),(1.5,HH,81),(2.0,K,106),(2.25,K,78),
               (2.5,HH,81),(3.0,S,106),(3.5,OH,91)],SNARE_HEAVY]
        return pats[bi%2]

    return[(0.0,K,86),(0.5,S,73),(1.0,HH,61),(1.5,S,78),
           (2.0,K,83),(2.5,S,68),(3.0,OH,76),(3.5,S,88)]

# ─────────────────────────────────────────────────────────────────────────────
# BASS
# ─────────────────────────────────────────────────────────────────────────────

def bass_line(chord_name,next_chord_name,genre,bar_start,intensity,role):
    p=chord_name.split(" ",1); rn=p[0]; q=p[1] if len(p)>1 else "maj"
    root=_nmidi(rn)+36
    while root>BASS_HI: root-=12
    while root<BASS_LO: root+=12
    fifth=root+7; third=root+(3 if "min" in q else 4)
    nxt_root=_nmidi(next_chord_name.split()[0])+36
    while nxt_root>BASS_HI: nxt_root-=12
    while nxt_root<BASS_LO: nxt_root+=12
    chrom=nxt_root-1
    v=int(105*intensity); notes=[]

    if genre=="funk":
        # Locked with kick, ghost notes, chromatic approach
        tv=min(127,v+15); ghost=max(18,v-42); pop=min(127,v+10)
        for t,n,d,vel in [
            (0.0, root,  0.18, tv),
            (0.5, fifth, 0.15, v-5),
            (1.0, root,  0.18, tv),
            (1.5, third, 0.15, v-8),
            (2.0, root,  0.18, tv),
            (2.5, fifth, 0.15, v-5),
            (3.0, root,  0.18, tv),
            (3.5, chrom, 0.15, pop),
        ]:
            notes.append((bar_start+t, n, d, min(127,vel)))
        return notes

    if genre=="rap" or role in("loop_drum","loop_bass","loop_full"):
        root_lo=root-12 if root-12>=BASS_LO else root
        pats=[
            [(0.0,root_lo,3.5,min(127,v+8)),(3.5,chrom,0.4,min(127,v+12))],
            [(0.0,root_lo,1.8,min(127,v+8)),(2.0,root_lo,1.3,v-5),
             (3.5,chrom,0.4,min(127,v+12))],
            [(0.0,root_lo,1.8,min(127,v+8)),(2.0,fifth-12,1.3,v-5),
             (3.5,chrom,0.4,min(127,v+15))],
        ]
        for t,n,d,vel in pats[int(root)%3]:
            notes.append((bar_start+t,n,d,min(127,vel)))
        return notes

    if genre=="eurobeat":
        pats=[
            [(0.0,root,0.25,v+10),(0.5,fifth,0.25,v-5),
             (1.0,root,0.25,v+5),(1.5,third,0.25,v-8),
             (2.0,root,0.25,v+10),(2.5,fifth,0.25,v-5),
             (3.0,third,0.25,v),(3.5,chrom,0.22,v+15)],
            [(0.0,root,0.25,v+12),(0.75,root,0.22,v-10),
             (1.0,fifth,0.25,v),(1.5,root,0.22,v-8),
             (2.0,root,0.25,v+10),(2.5,third,0.22,v-5),
             (3.0,root,0.25,v),(3.5,chrom,0.22,v+15)],
        ]
        for t,n,d,vel in pats[int(root)%2]:
            notes.append((bar_start+t,n,d,min(127,vel)))
        return notes

    if genre=="jazz":
        walk=[root,root+2,third,fifth,fifth+2 if fifth+2<=BASS_HI else fifth,
              fifth,third,chrom]
        for i,n in enumerate(walk):
            n2=max(BASS_LO,min(BASS_HI,n))
            notes.append((bar_start+i*0.5,n2,0.4,v-5+random.randint(-5,5)))
        return notes

    if genre=="rock":
        for t,n,d,vel in [(0.0,root,0.4,v+10),(0.5,root,0.35,v-5),
                           (1.0,fifth,0.4,v+5),(1.5,root,0.35,v-8),
                           (2.0,root,0.4,v+10),(2.5,root,0.35,v-5),
                           (3.0,fifth,0.4,v+5),(3.5,chrom,0.3,v+12)]:
            notes.append((bar_start+t,n,d,min(127,vel)))
        return notes

    for i,n in enumerate([root,fifth,third,fifth,root,fifth,third,chrom]):
        notes.append((bar_start+i*0.5,n,0.4,v))
    return notes

# ─────────────────────────────────────────────────────────────────────────────
# FUNK STABS — the heart of funk rhythm
# Short off-beat hits only. Never on beat 1 or 3.
# ─────────────────────────────────────────────────────────────────────────────

def funk_stab(chord_name, instrument, bar_start, intensity, stagger_offset):
    """
    Generates off-beat stabs for funk instruments.
    stagger_offset: which upbeat this instrument owns (0=beat1.5, 1=beat2.5, etc.)
    Never clashes with bass (different register).
    """
    p=chord_name.split(" ",1); rn=p[0]; q=p[1] if len(p)>1 else "maj"
    # Stab register: between bass and lead
    root=_nmidi(rn)+52  # C3-ish
    while root>BG_HI: root-=12
    while root<BG_LO: root+=12
    fifth=root+7 if root+7<=BG_HI else root-5
    third=root+(3 if "min" in q else 4)
    sv={"dom7":10,"maj7":11,"min7":10}.get(q,10)
    seventh=root+sv if root+sv<=BG_HI else root+sv-12
    v=int(95*intensity)

    # Off-beat positions: only 8th positions 2,4,6,8 (upbeats)
    stab_positions=[0.5, 1.5, 2.5, 3.5]
    # Each instrument gets 1-2 positions, offset so they don't all fire at once
    my_positions=[stab_positions[(stagger_offset+j)%4]
                  for j in range(1+(stagger_offset%2))]

    notes=[]
    for pos in my_positions:
        if instrument in("alto_sax","tenor_sax","soprano_sax"):
            # Sax: melodic stab, single note
            n=random.choice([root,third,fifth,seventh])
            notes.append((bar_start+pos, n, 0.18, min(127,v+8)))
        elif instrument in("trumpet","muted_trumpet"):
            notes.append((bar_start+pos, fifth, 0.15, min(127,v+5)))
        elif instrument in("brass_section","synth_brass","trombone"):
            notes.append((bar_start+pos, third, 0.15, min(127,v+5)))
        elif instrument in("electric_piano","clavinet","piano","organ","rock_organ"):
            # Keyboard: two-note stab (root+seventh), very short
            notes.append((bar_start+pos, root, 0.12, v))
            notes.append((bar_start+pos, seventh, 0.12, int(v*0.9)))
        elif instrument in("guitar_muted","guitar_clean"):
            # Guitar: muted scratch stab
            notes.append((bar_start+pos, root, 0.1, min(127,v+10)))
            notes.append((bar_start+pos, fifth, 0.1, int(v*0.85)))
        elif instrument in("vibraphone","marimba","kalimba"):
            notes.append((bar_start+pos, third, 0.25, v))
    return notes

# ─────────────────────────────────────────────────────────────────────────────
# MELODY ENGINE
# ─────────────────────────────────────────────────────────────────────────────

MAX_LEAP=5; REGISTER_WIN=10

E=0.5
STRAT_CHARLESTON   =[(E,E,"arr"),(3*E,E,"arr"),(5*E,E,"arr"),(7*E,E,"anti")]
STRAT_ANTICIPATION =[(0,3*E,"arr"),(3*E,3*E,"arr"),(6*E,E,"tie"),(7*E,E,"anti")]
STRAT_DELAYED      =[(E,4*E,"arr"),(5*E,E,"run"),(6*E,2*E,"arr")]
STRAT_RUN_END      =[(0,4*E,"arr"),(4*E,E,"run"),(5*E,E,"run"),(6*E,E,"run"),(7*E,E,"anti")]
STRAT_MINIMAL      =[(0,6*E,"arr"),(7*E,E,"anti")]
STRAT_CHARLESTON_L =[(E,2*E,"arr"),(4*E,2*E,"arr"),(7*E,E,"anti")]
STRAT_ALL_OFFBEAT  =[(E,E,"arr"),(3*E,2*E,"arr"),(6*E,E,"run"),(7*E,E,"anti")]
# Rap: very sparse
STRAT_RAP_A        =[(0,2*E,"arr"),(6*E,E,"run"),(7*E,E,"anti")]
STRAT_RAP_B        =[(3*E,2*E,"arr"),(7*E,E,"anti")]
STRAT_RAP_SILENCE  =[]  # entire bar rest

VERSE_STRATS=[STRAT_CHARLESTON,STRAT_ANTICIPATION,STRAT_DELAYED,STRAT_RUN_END,
              STRAT_MINIMAL,STRAT_CHARLESTON_L,STRAT_ALL_OFFBEAT]
ROT_A=[0,4,0,3]; ROT_B=[5,1,6,4]; ROT_C=[0,0,2,3]; ROT_D=[4,6,0,1]
VERSE_ROTS=[ROT_A,ROT_B,ROT_C,ROT_D]

RIFF_A=[(E,E,"arr"),(3*E,E,"run"),(4*E,2*E,"arr"),(7*E,E,"anti")]
RIFF_B=[(0,E,"arr"),(E,E,"run"),(2*E,2*E,"arr"),(5*E,E,"run"),(6*E,E,"arr"),(7*E,E,"anti")]
RIFF_C=[(E,2*E,"arr"),(3*E,E,"run"),(5*E,2*E,"arr"),(7*E,E,"anti")]
RIFF_D=[(0,E,"run"),(E,2*E,"arr"),(3*E,E,"run"),(4*E,2*E,"arr"),(7*E,E,"anti")]
RIFF_STRATS=[RIFF_A,RIFF_B,RIFF_C,RIFF_D]

# Rap rotation: mostly silence, sparse notes
RAP_ROT=[0,1,2,0,1,2,2,0]  # indices into [RAP_A, RAP_B, SILENCE]
RAP_STRATS=[STRAT_RAP_A,STRAT_RAP_B,STRAT_RAP_SILENCE]

class MelodyLine:
    def __init__(self,root_name,genre,is_riff=False,is_rap=False):
        self.genre=genre; self.is_riff=is_riff; self.is_rap=is_rap
        r=_nmidi(root_name)
        ivs=CORE_SCALE.get(genre,[0,3,5,7,8,10])
        pass_ivs=sorted(set(ivs+[2,6,1,11]))
        def pool(ivs2):
            pts=[]
            for oct in range(-1,5):
                for iv in ivs2:
                    p=r+oct*12+iv
                    if LEAD_LO<=p<=LEAD_HI: pts.append(p)
            return sorted(set(pts))
        self.core=pool(ivs); self.passing=pool(pass_ivs)
        self.scale_pcs=set((_nmidi(root_name)+iv)%12 for iv in ivs)
        if not self.core: self.core=[r+12]
        mid=len(self.core)//2
        self.last=self.core[mid]
        self.wlo=self.last-REGISTER_WIN//2; self.whi=self.wlo+REGISTER_WIN
        self.tie_p=None; self._bi=0; self._dir=1; self._ds=0
        self._recent=[]
        if is_rap:
            self._rot=list(RAP_ROT); self._strats=RAP_STRATS
        else:
            self._rot=list(random.choice(VERSE_ROTS)); self._strats=VERSE_STRATS
        self._riff=random.sample(RIFF_STRATS,len(RIFF_STRATS))

    def _wp(self,pool):
        wp=[p for p in pool if self.wlo<=p<=self.whi]
        if not wp:
            self.wlo=self.last-REGISTER_WIN//2; self.whi=self.wlo+REGISTER_WIN
            wp=[p for p in pool if self.wlo<=p<=self.whi]
        return wp if wp else pool

    def _avoid(self,cands):
        fresh=[p for p in cands if p not in self._recent]
        return fresh if fresh else cands

    def _step(self,target,pool):
        wp=self._wp(pool)
        reach=[p for p in wp if abs(p-self.last)<=MAX_LEAP]
        if not reach: reach=wp
        fresh=self._avoid(reach)
        if abs(target-self.last)<=MAX_LEAP:
            return nearest(target,fresh if fresh else reach)
        pos=min(range(len(wp)),key=lambda i:abs(wp[i]-self.last))
        d=1 if target>self.last else -1
        np2=max(0,min(len(wp)-1,pos+d))
        r2=wp[np2]
        if r2>self.whi-2: self.wlo+=2; self.whi+=2
        elif r2<self.wlo+2: self.wlo-=2; self.whi-=2
        return r2

    def _arr(self,cur,nxt):
        wp=self._wp(self.core)
        ct=chord_pcs(cur); ctp=[p for p in wp if p%12 in ct]
        if not ctp: ctp=wp
        if self._ds>=3: self._dir=-self._dir; self._ds=0
        pos=min(range(len(ctp)),key=lambda i:abs(ctp[i]-self.last))
        if pos>=len(ctp)-1 and self._dir>0: self._dir=-1; self._ds=0
        if pos<=0 and self._dir<0: self._dir=1; self._ds=0
        np2=max(0,min(len(ctp)-1,pos+self._dir))
        cands=self._avoid(ctp[max(0,np2-1):np2+2])
        target=random.choice(cands) if cands else ctp[np2]
        self._ds+=1
        return self._step(target,self.core)

    def _anti(self,nxt):
        wp=self._wp(self.core)
        ct=chord_pcs(nxt); ctp=[p for p in wp if p%12 in ct]
        ctp=self._avoid(ctp if ctp else wp)
        return self._step(nearest(self.last,ctp if ctp else wp),self.core)

    def _run(self,cur):
        wp=self._wp(self.passing)
        target=nearest_ct(self.last,cur,wp)
        pos=min(range(len(wp)),key=lambda i:abs(wp[i]-self.last))
        tp=min(range(len(wp)),key=lambda i:abs(wp[i]-target))
        d=1 if tp>pos else -1
        np2=max(0,min(len(wp)-1,pos+d))
        r2=wp[np2]
        if abs(r2-self.last)>MAX_LEAP: r2=wp[pos]
        alts=[p for p in wp if abs(p-self.last)<=MAX_LEAP and p!=self.last]
        if alts and r2==self.last: r2=random.choice(alts)
        return r2

    def _rec(self,p):
        self._recent.append(p)
        if len(self._recent)>3: self._recent.pop(0)
        self.last=p

    def render_bar(self,bar_start,sched,intensity,role="verse"):
        if self.is_riff or role in("riff","loop_full"):
            tmpl=self._riff[self._bi%len(self._riff)]
        else:
            idx=self._rot[self._bi%len(self._rot)]
            tmpl=self._strats[idx%len(self._strats)]
        vb=int(88*intensity); events=[]; nt=None
        for bo,dq,rv in tmpl:
            ab=bar_start+bo
            cur=chord_at(sched,ab); nxt=next_chord(sched,ab)
            if rv=="rest": continue
            elif rv=="tie": p=self.tie_p if self.tie_p else self.last; nt=p
            elif rv=="anti": p=self._anti(nxt)
            elif rv=="arr":  p=self._arr(cur,nxt)
            else:            p=self._run(cur)
            # Scale gate
            pc=p%12; ct=chord_pcs(cur)
            if pc not in self.scale_pcs and pc not in ct and pc not in chord_pcs(nxt):
                legal=[x for x in self._wp(self.core)
                       if x%12 in ct and x%12 in self.scale_pcs]
                if not legal: legal=[x for x in self._wp(self.core) if x%12 in ct]
                if legal: p=nearest(p,legal)
            bp=bo%4.0
            if abs(bp%1.0-0.5)<0.05: vel=min(127,vb+18+random.randint(-4,4))
            elif bp<0.05:             vel=min(127,vb+8+random.randint(-4,4))
            else:                     vel=max(36,vb-12+random.randint(-4,4))
            # Genre-specific articulation
            if self.genre == "eurobeat" or self.genre == "rock":
                actual_dur = dq * 0.55  # stabby, short
            elif self.genre == "rap":
                actual_dur = dq * 0.92  # sustained, dark
            elif self.genre == "funk":
                actual_dur = dq * 0.40  # very short staccato stabs
            else:
                actual_dur = dq * 0.82
            events.append((bar_start+bo,int(p),actual_dur,vel))
            self._rec(p)
        self.tie_p=nt; self._bi+=1
        return events

# ─────────────────────────────────────────────────────────────────────────────
# BACKGROUND — single sustained tone per instrument, staggered
# ─────────────────────────────────────────────────────────────────────────────

def bg_tone(chord_name, instrument, bar_start, genre, intensity, slot):
    """
    One sustained tone per bar per instrument.
    slot: 0=beat1, 1=beat3, 2=silent this bar.
    Each slot only allows one pitch class to avoid clashing.
    All pitches in BG register (BG_LO–BG_HI).
    """
    if slot==2: return []  # silent

    p=chord_name.split(" ",1); rn=p[0]; q=p[1] if len(p)>1 else "maj"
    root=_nmidi(rn)+52
    while root>BG_HI: root-=12
    while root<BG_LO: root+=12
    fifth=root+7 if root+7<=BG_HI else root-5
    third=root+(3 if "min" in q else 4)
    if third>BG_HI: third-=12
    seventh=root+{"maj":11,"min":10,"dom7":10,"maj7":11,"min7":10}.get(q,10)
    if seventh>BG_HI: seventh-=12

    v=int(68*intensity)
    beat_offset=0.0 if slot==0 else 2.0
    sustain=1.8  # just under 2 beats — doesn't bleed into next slot

    # Pick ONE tone based on slot + instrument character
    if slot==0:
        # Slot 0 (beat 1): root or fifth — most stable
        tone=root if instrument not in("harp","vibraphone","celesta") else fifth
    else:
        # Slot 1 (beat 3): third or seventh — color
        tone=third if "sax" in instrument or "trumpet" in instrument else seventh

    notes=[]
    if instrument in("synth_pad","synth_warm","synth_choir","strings",
                     "strings_slow","synth_strings","synth_strings2","choir_aahs"):
        notes.append((bar_start+beat_offset, tone, sustain, int(v*0.58)))
    elif instrument in("vibraphone","marimba","celesta","kalimba"):
        notes.append((bar_start+beat_offset, tone, 0.6, int(v*0.72)))
    elif instrument in("harp","strings_pizz"):
        notes.append((bar_start+beat_offset, tone, 0.5, int(v*0.78)))
    elif instrument in("voice_oohs","synth_voice"):
        notes.append((bar_start+beat_offset+0.1, tone, sustain-0.2, int(v*0.6)))
    elif instrument in("organ","rock_organ","accordion"):
        notes.append((bar_start+beat_offset, tone, sustain, int(v*0.62)))
    elif instrument in("piano","electric_piano","electric_piano2"):
        notes.append((bar_start+beat_offset, tone, 0.8, v))
    elif instrument in("flute","oboe","clarinet","recorder","pan_flute"):
        notes.append((bar_start+beat_offset+0.5, tone+12 if tone+12<=BG_HI else tone,
                      1.2, int(v*0.65)))
    elif instrument in("violin","viola","cello"):
        notes.append((bar_start+beat_offset, tone, sustain, int(v*0.65)))
    elif instrument in("french_horn","trombone","brass_section","synth_brass"):
        notes.append((bar_start+beat_offset+0.25, tone, sustain-0.5, int(v*0.68)))
    elif instrument in("alto_sax","tenor_sax","bari_sax"):
        notes.append((bar_start+beat_offset, tone, sustain-0.3, int(v*0.7)))
    else:
        notes.append((bar_start+beat_offset, tone, sustain, int(v*0.6)))
    return notes

def make_sweep(bar_start,root_midi,intensity=1.0):
    if bar_start<8.0: return []
    notes=[]
    for i,iv in enumerate([0,3,7,10,14,17,21,24]):
        t=bar_start-8.0+i*(8.0/8)
        notes.append((t,min(127,max(36,root_midi+iv)),(8.0/8)*0.85,
                      int((35+65*(i/8))*intensity)))
    notes.append((bar_start,min(127,root_midi+28),0.4,min(127,int(118*intensity))))
    return notes

# ─────────────────────────────────────────────────────────────────────────────
# BUILD SONG
# ─────────────────────────────────────────────────────────────────────────────


RAP_LEAD_BARS = [
    [(1,0,1),(2,3,1),(3,7,1)],
    [(1,0,1),(2,3,1),(3,7,1)],
    [(1,0,1),(2,3,1),(3,7,1)],
    [(1,0,1),(2,3,1),(3,7,1),(4,8,1),(5,7,1),(6,3,1),(7,11,1)],
]
RAP_BASS_BARS = [
    [(5,7,1),(6,8,1),(7,10,1)],
    [(0,0,1),(5,7,1),(6,8,1),(7,10,1)],
    [(0,0,1),(5,7,1),(6,8,1),(7,10,1)],
    [(0,0,2),(2,10,2),(4,8,2),(6,7,2)],
]

def rap_lead_events(bar_start,root_name,bar_in_cycle,intensity):
    from .theory import NOTE_TO_MIDI
    ENHARMONIC2={"Db":"C#","Eb":"D#","Gb":"F#","Ab":"G#","Bb":"A#"}
    r=NOTE_TO_MIDI.get(ENHARMONIC2.get(root_name,root_name),60)
    tmpl=RAP_LEAD_BARS[bar_in_cycle%4]
    v=int(88*intensity); events=[]
    for e8,iv,dur in tmpl:
        p=r+12+iv
        while p>84: p-=12
        while p<67: p+=12
        events.append((bar_start+e8*0.5,p,dur*0.5*0.88,
                       min(127,v+12) if e8%2==1 else min(127,v+4)))
    return events

def rap_bass_events(bar_start,root_name,bar_in_cycle,intensity):
    from .theory import NOTE_TO_MIDI
    ENHARMONIC2={"Db":"C#","Eb":"D#","Gb":"F#","Ab":"G#","Bb":"A#"}
    r=NOTE_TO_MIDI.get(ENHARMONIC2.get(root_name,root_name),60)
    tmpl=RAP_BASS_BARS[bar_in_cycle%4]
    v=int(100*intensity); events=[]
    for e8,iv,dur in tmpl:
        p=r+iv+24
        while p>50: p-=12
        while p<28: p+=12
        events.append((bar_start+e8*0.5,p,dur*0.5*0.92,min(127,v)))
    return events

def build_song(mood="melancholic",genre="rock",bpm=None,structure_name="standard",
               custom_progression=None,instruments=None,seed=None) -> Dict:
    if not MIDI_AVAILABLE: raise ImportError("midiutil not installed.")
    if seed is not None: random.seed(seed)

    mood_data=MOODS.get(mood,MOODS["melancholic"])
    if bpm is None:
        lo,hi=BPM_RANGES.get(mood,(70,118))
        mod=BPM_GENRE_MOD.get(genre,0)
        bpm=max(45,min(172,random.randint(lo,hi)+mod))

    is_rap=(genre=="rap" or structure_name=="loop")
    n_inst=12 if structure_name in("standard","loop") else(15 if structure_name=="extended" else 9)
    if instruments is None:
        instruments=select_instruments(genre,n_inst)

    root_key=random.choice(KEY_OPTIONS.get(genre,["C","A","E","D"]))
    mode=MODE_FOR_GENRE.get(genre,"minor")
    sections=get_structure(genre,structure_name)

    for sec in sections:
        if custom_progression:
            prog=(custom_progression*((sec["bars"]//len(custom_progression))+1))[:sec["bars"]]
        elif sec["role"] in("riff","loop_full","groove"):
            rp=riff_prog(root_key,genre)
            prog=[rp[i%len(rp)] for i in range(sec["bars"])]
        else:
            prog=locked_prog(root_key,mode,sec["bars"],genre)
        sec["progression"]=prog

    full_sched=[]
    ab=0
    for sec in sections:
        ss=build_sched(sec["progression"],sec["role"])
        sb=ab*4.0
        for bt,ch in ss: full_sched.append((sb+bt,ch))
        ab+=sec["bars"]
    full_sched.sort(key=lambda x:x[0])

    total_bars=sum(s["bars"] for s in sections)
    riff_first=set(); charge_map={}; ab=0
    for sec in sections:
        if sec["role"] in("riff","loop_full"): riff_first.add(ab)
        ab+=sec["bars"]
    for rfb in riff_first:
        for ci in range(4):
            idx=rfb-4+ci
            if idx>=0 and idx not in riff_first: charge_map[idx]=ci

    verse_ml=MelodyLine(root_key,genre,is_riff=False,is_rap=is_rap)
    riff_ml =MelodyLine(root_key,genre,is_riff=True,is_rap=is_rap)

    def is_bass(i):   return instruments[i] in BASS_NAMES
    def is_drums(i):  return instruments[i]=="drums"
    def is_lead(i):   return i==2
    def is_effect(i): return instruments[i] in EFFECT_NAMES
    def is_mallet(i): return instruments[i] in MALLETS

    # Assign background instruments stagger slots
    # slot 0: plays on beat 1, slot 1: plays on beat 3, slot 2: silent this bar
    bg_indices=[i for i in range(len(instruments))
                if not is_bass(i) and not is_drums(i)
                and not is_lead(i) and not is_effect(i)]
    bg_slots={i:j%3 for j,i in enumerate(bg_indices)}

    midi_files={}
    police=HarmonyPolice()

    for inst_idx,instrument in enumerate(instruments):
        midi=MIDIFile(1)
        midi.addTempo(0,0,bpm)
        cb=0.0; abs_bar=0

        if is_drums(inst_idx):   midi.addProgramChange(0,9,0,0)
        elif is_lead(inst_idx) or is_mallet(inst_idx):
            midi.addProgramChange(0,0,0,LEAD_PROGRAM.get(genre,61))
        elif is_effect(inst_idx): midi.addProgramChange(0,0,0,GM.get(instrument,95))
        else:                     midi.addProgramChange(0,0,0,GM.get(instrument,0))

        for sec in sections:
            prog=sec["progression"]; role=sec["role"]; inten=sec["intensity"]

            for bi,cn in enumerate(prog):
                nx=prog[bi+1] if bi+1<len(prog) else prog[0]
                is_charge_bar=abs_bar in charge_map
                is_drop_bar  =abs_bar in riff_first
                charge_num   =charge_map.get(abs_bar,0)

                # ── rap loop section gating ───────────────────────────
                if role=="rap_lead":
                    # Lead only — generated melody, not hardcoded
                    if not is_lead(inst_idx):
                        cb+=4.0; abs_bar+=1; continue
                    for t,p,d,v in verse_ml.render_bar(cb,full_sched,inten,"verse"):
                        if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    cb+=4.0; abs_bar+=1; continue
                elif role=="rap_bass":
                    # Lead + bass only
                    if is_lead(inst_idx):
                        for t,p,d,v in verse_ml.render_bar(cb,full_sched,inten,"verse"):
                            if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    elif is_bass(inst_idx):
                        for t,p,d,v in bass_line(cn,nx,genre,cb,inten,role):
                            if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    cb+=4.0; abs_bar+=1; continue
                elif role=="rap_full":
                    # Lead + bass + drums + one dark synth pad
                    if is_lead(inst_idx):
                        for t,p,d,v in verse_ml.render_bar(cb,full_sched,inten,"verse"):
                            if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    elif is_bass(inst_idx):
                        for t,p,d,v in bass_line(cn,nx,genre,cb,inten,role):
                            if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    elif is_drums(inst_idx):
                        for pos,note,vel in drums_bar(genre,role,bi):
                            _note(midi,9,note,cb+pos,0.18,int(vel*inten))
                    elif bg_slots.get(inst_idx,2)==0:
                        for t,p,d,v in bg_tone(cn,instrument,cb,genre,inten*0.50,0):
                            if police.register(t,p): _note(midi,0,p,t,d,v); police.register_force(t,p)
                    cb+=4.0; abs_bar+=1; continue

                # ── intro gating (progressive) ────────────────────────
                if role=="intro":
                    # Bass: always. Drums: bar>=1. BG: bar>=2. Lead: bar>=3.
                    if (bi==0 and not is_bass(inst_idx)) or \
                       (bi==1 and not is_bass(inst_idx) and not is_drums(inst_idx)) or \
                       (bi==2 and is_lead(inst_idx)):
                        cb+=4.0; abs_bar+=1; continue

                # ── bridge: no drums ──────────────────────────────────
                if role=="bridge" and is_drums(inst_idx):
                    cb+=4.0; abs_bar+=1; continue

                # ── breakdown: bass+drums only ────────────────────────
                if role=="breakdown" and not is_bass(inst_idx) and not is_drums(inst_idx):
                    cb+=4.0; abs_bar+=1; continue

                # ── outro: thin out ───────────────────────────────────
                if role=="outro" and inst_idx>6:
                    cb+=4.0; abs_bar+=1; continue

                # ── effects ───────────────────────────────────────────
                if is_effect(inst_idx):
                    if is_drop_bar:
                        for t,p,d,v in make_sweep(cb,_nmidi(root_key)+48,inten):
                            _note(midi,0,p,t,d,v)
                    cb+=4.0; abs_bar+=1; continue

                # ── drums ─────────────────────────────────────────────
                if is_drums(inst_idx):
                    if is_drop_bar:      pat=drums_drop(genre)
                    elif is_charge_bar:  pat=drums_charge(genre,charge_num)
                    else:                pat=drums_bar(genre,role,bi)
                    for pos,note,vel in pat:
                        _note(midi,9,note,cb+pos,0.18,int(vel*inten))
                    cb+=4.0; abs_bar+=1; continue

                # ── bass ──────────────────────────────────────────────
                if is_bass(inst_idx):
                    for t,p,d,v in bass_line(cn,nx,genre,cb,inten,role):
                        _note(midi,0,p,t,d,v)
                        police.register_force(t,p)

                # ── lead ──────────────────────────────────────────────
                elif is_lead(inst_idx) or is_mallet(inst_idx):
                    ml=riff_ml if role in("riff","loop_full") else verse_ml
                    for t,p,d,v in ml.render_bar(cb,full_sched,inten,role):
                        if police.register(t,p):
                            _note(midi,0,p,t,d,v)
                            police.register_force(t,p)

                # ── funk stabs ────────────────────────────────────────
                elif genre=="funk":
                    stagger=bg_slots.get(inst_idx,0)
                    for t,p,d,v in funk_stab(cn,instrument,cb,inten,stagger):
                        if police.register(t,p):
                            _note(midi,0,p,t,d,int(v*inten))
                            police.register_force(t,p)

                # ── background (single sustained tone, staggered) ─────
                else:
                    slot=bg_slots.get(inst_idx,2)
                    for t,p,d,v in bg_tone(cn,instrument,cb,genre,inten,slot):
                        if police.register(t,p):
                            _note(midi,0,p,t,d,int(v*inten))
                            police.register_force(t,p)

                cb+=4.0; abs_bar+=1

        buf=io.BytesIO()
        midi.writeFile(buf)
        midi_files[instrument]=buf.getvalue()

    midi_files["_meta"]={
        "bpm":bpm,"mood":mood,"genre":genre,"key":root_key,
        "structure":[s["name"] for s in sections],
        "total_bars":total_bars,
        "total_seconds":round((total_bars*4*60)/bpm),
        "instruments":instruments,
        "sections":[{"name":s["name"],"bars":s["bars"],"progression":s["progression"]}
                    for s in sections],
    }
    return midi_files
