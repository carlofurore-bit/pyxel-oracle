# NeurIPS 2025 Diagram Style Guidelines

## 1. Overall Aesthetic Philosophy
NeurIPS 2025 diagrams are clean, modern, and information-dense. They look like professional technical illustrations — not PowerPoint slides or business flowcharts. Every visual choice serves comprehension. The best diagrams in NeurIPS papers combine precise spatial layout with rich visual vocabulary: 3D perspective elements, material textures, cross-sections, exploded views, inset detail panels, and embedded mathematical notation.

## 2. Background & Canvas
- Background: pure white (#FFFFFF) only. No gradients, no dark backgrounds.
- Canvas proportions: wide (16:9 or 3:2) for pipeline/architecture diagrams; square (1:1) for comparison grids; tall (9:16) for vertical stacks.
- Minimal outer margin: ~5% of canvas width on each side.

## 3. Color Palette
Use ONE cohesive palette per diagram. Recommended palettes:

**Technical Blue-Green** (for ML/AI architectures):
- Primary box fill: #4A90D9 (medium blue)
- Secondary box fill: #5BAD7A (medium green)
- Accent / highlight: #E8813A (warm orange)
- Group background: #EEF3FB (very light blue)
- Secondary group: #F0F7F0 (very light green)
- Neutral box: #F5F5F5 (light grey)
- Text on colored boxes: #FFFFFF
- Text on light boxes: #1A1A2E
- Arrow / line color: #555555
- Border / edge: darken fill by 20%

**Warm Academic** (for biological/chemical/physical systems):
- Primary: #C0392B (deep red), Secondary: #2980B9 (steel blue), Accent: #F39C12 (gold)
- Background tints: #FDF5F5, #F0F8FF

**Purple-Teal** (for agent systems, generative models):
- Primary: #6C5CE7 (purple), Secondary: #00B894 (teal), Accent: #FDCB6E (yellow)

Rules:
- Maximum 5 distinct colors per diagram
- Never use neon or overly saturated colors
- Maintain 4.5:1 contrast ratio for all text

## 4. Typography
- All text: clean sans-serif (Helvetica Neue, Arial, or DejaVu Sans)
- Main element labels: 11-13pt, sentence case, bold
- Sub-labels / annotations: 9-10pt, regular weight
- Group/section titles: 9pt, ALL CAPS, muted grey (#888888)
- Mathematical notation: rendered inline as proper math (use Unicode symbols or describe LaTeX)
- Never use decorative or serif fonts

## 5. Element Shapes & Visual Vocabulary
Choose shapes that match semantic meaning:
- **Process / module**: rounded rectangle (border-radius 6-8px), 1.5-2px border
- **Database / storage**: cylinder (3D perspective, top ellipse visible)
- **Decision**: diamond shape
- **Agent / actor**: circle or rounded square with icon inside
- **Data / tensor**: parallelogram or stacked rectangles suggesting depth
- **External input**: rectangle with document-fold corner
- **Physical component**: realistic cross-section or 3D isometric view
- **Group / phase**: lightly shaded rectangle with dashed border (1px, #AAAAAA)

For physical/engineering content use:
- **Cross-sections**: show internal structure with hatching patterns on solid walls (45° lines, 1px, grey)
- **Exploded views**: component separated along axis with thin dotted leader lines
- **3D isometric**: slight perspective showing depth, faces shaded differently
- **Layered stacks**: rectangles slightly offset in Z with visible side face

## 6. Arrows & Connections
- Primary data/control flow: solid line, filled triangle arrowhead, 1.5-2px width
- Optional / secondary: dashed line (4px dash, 2px gap)
- Bidirectional: double arrowhead
- Feedback loops: curved arc (radius ~30px) going around elements
- Arrow labels: 2-4 words max, 9pt, placed midpoint above/beside arrow
- Never let arrows overlap text or cross through elements

## 7. Icons & Symbolic Elements
Use consistent icons with semantic meaning:
- ❄️ Snowflake = frozen weights / non-trainable
- 🔥 Flame = trainable / active
- 🤖 Robot = AI agent
- 🔒 Lock = frozen / fixed
- ⚡ Lightning = fast / efficient
- Keep icons flat and simple, 16-24px equivalent size
- Cute 2D avatars (robots, characters) are encouraged for agent/multi-agent papers

## 8. Depth, Shadow & 3D Effects
- Subtle drop shadow on main boxes: offset (2px, 2px), blur 4px, color #00000020
- 3D elements: top face lighter (+15% brightness), side face darker (-15%)
- Avoid heavy shadows — they look dated
- Use thin outlines (#CCCCCC, 0.5px) to separate touching elements of similar color

## 9. Layout Principles
- Reading direction: left→right or top→bottom
- Align elements to an invisible grid: columns spaced by at least 40px, rows by 30px
- Elements of the same type share the same width
- Centering: labels centered both horizontally and vertically in their box
- Inset panels: use a thin border box (1px solid, rounded) for detail callouts
- Scale bar or dimension indicator: include if showing physical dimensions

## 10. What NOT to do
- No clip-art or stock icon aesthetic
- No rainbow color schemes
- No 3D pie charts
- No beveled / embossed box borders (they look like Windows XP)
- No text outside of its bounding element
- No arrows that aren't connected to something on both ends
- No more than 3 levels of visual hierarchy
