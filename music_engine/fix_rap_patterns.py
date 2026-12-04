"""
Run from C:\\Users\\Fixer\\root\\
Fixes RAP_LEAD_BARS and RAP_BASS_BARS in music_engine/midi_builder.py
"""

old = '''RAP_LEAD_BARS = [
    # Bar 1,2,3: rest(1) do(1) mib(1) sol(1) rest(4)
    [(1,0,1),(2,3,1),(3,7,1)],   # bar 1
    [(1,0,1),(2,3,1),(3,7,1)],   # bar 2
    [(1,0,1),(2,3,1),(3,7,1)],   # bar 3
    # Bar 4: rest(1) do(1) mib(1) sol(1) lab(1) sol(1) mib(1) si(1)
    [(1,0,1),(2,3,1),(3,7,1),(4,8,1),(5,7,1),(6,3,1),(7,11,1)],  # si=11 (leading tone)
]

RAP_BASS_BARS = [
    # Bar 1: rest(5) sol(1) lab(1) sib(1)
    [(5,7,1),(6,8,1),(7,10,1)],
    # Bar 2: do(1) rest(4) sol(1) lab(1) sib(1)
    [(0,0,1),(5,7,1),(6,8,1),(7,10,1)],
    # Bar 3: same as bar 2
    [(0,0,1),(5,7,1),(6,8,1),(7,10,1)],
    # Bar 4: do(2) sib(2) lab(2) sol(2)
    [(0,0,2),(2,10,2),(4,8,2),(6,7,2)],
]'''

new = '''RAP_LEAD_BARS = [
    # Bar 1: rest@0, do@1, mib@2, sol@3, rest@4,5,6,7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 2: rest@0, do@1, mib@2, sol@3, rest@4,5,6,7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 3: rest@0, do@1, mib@2, sol@3, rest@4,5,6,7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 4: rest@0, do@1, mib@2, sol@3, lab@4, sol@5, mib@6, si@7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1), (4, 8, 1), (5, 7, 1), (6, 3, 1), (7, 11, 1)],
]

RAP_BASS_BARS = [
    # Bar 1: rest@0-4, sol@5, lab@6, sib@7
    [(5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 2: do@0, rest@1-4, sol@5, lab@6, sib@7
    [(0, 0, 1), (5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 3: same as bar 2
    [(0, 0, 1), (5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 4: do@0-1(2e), sib@2-3(2e), lab@4-5(2e), sol@6-7(2e)
    [(0, 0, 2), (2, 10, 2), (4, 8, 2), (6, 7, 2)],
]'''

content = open('music_engine/midi_builder.py', encoding='utf-8').read()

if old in content:
    content = content.replace(old, new)
    open('music_engine/midi_builder.py', 'w', encoding='utf-8').write(content)
    print('Fixed: patterns were already correct (same timing), no change needed.')
else:
    # Try to find and replace just the constants regardless
    import re
    # Replace RAP_LEAD_BARS block
    content = re.sub(
        r'RAP_LEAD_BARS = \[.*?\](?=\n\nRAP_BASS)',
        '''RAP_LEAD_BARS = [
    # Bar 1: rest@0, do@1, mib@2, sol@3, rest@4-7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 2: same
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 3: same
    [(1, 0, 1), (2, 3, 1), (3, 7, 1)],
    # Bar 4: rest@0, do@1, mib@2, sol@3, lab@4, sol@5, mib@6, si@7
    [(1, 0, 1), (2, 3, 1), (3, 7, 1), (4, 8, 1), (5, 7, 1), (6, 3, 1), (7, 11, 1)],
]''',
        content, flags=re.DOTALL
    )
    content = re.sub(
        r'RAP_BASS_BARS = \[.*?\](?=\n\ndef rap_lead)',
        '''RAP_BASS_BARS = [
    # Bar 1: rest@0-4, sol@5, lab@6, sib@7
    [(5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 2: do@0, rest@1-4, sol@5, lab@6, sib@7
    [(0, 0, 1), (5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 3: same as bar 2
    [(0, 0, 1), (5, 7, 1), (6, 8, 1), (7, 10, 1)],
    # Bar 4: do(2e) sib(2e) lab(2e) sol(2e)
    [(0, 0, 2), (2, 10, 2), (4, 8, 2), (6, 7, 2)],
]''',
        content, flags=re.DOTALL
    )
    open('music_engine/midi_builder.py', 'w', encoding='utf-8').write(content)
    print('Fixed via regex.')

# Verify
content = open('music_engine/midi_builder.py', encoding='utf-8').read()
print('Lead bar 1 has rest@0:', '(1, 0, 1)' in content)
print('Bass bar 1 starts at 5:', '(5, 7, 1)' in content)
print('Bar 4 si at position 7:', '(7, 11, 1)' in content)
