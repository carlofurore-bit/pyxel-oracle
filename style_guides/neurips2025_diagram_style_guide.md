# NeurIPS 2025 Diagram Style Guide
# Pyxel Oracle — Enhanced Edition
# Used by: StylistAgent (agents/stylist_agent.py)

---

## 1. Canvas & Background

- **Background color**: Pure white `#FFFFFF` or extremely light `#F7F8FC` — no gradients, no textures
- **Margins**: 40px on all sides minimum
- **Aspect ratio**: 16:9 (landscape) for multi-stage pipelines; 4:3 for comparison/side-by-side diagrams
- **Resolution target**: 1536×1024px (gpt-image-1 native size)

---

## 2. Color Palettes by Research Domain

Diagrams should use ONE coherent palette. Pick based on the paper's domain:

### General AI / Deep Learning (default)
| Role | Color | HEX |
|------|-------|-----|
| Primary | Muted blue | `#4A90D9` |
| Secondary | Sage green | `#5BAD7A` |
| Accent | Warm orange | `#E8813A` |
| Group fill (blue) | Light blue tint | `#EEF3FB` |
| Group fill (green) | Light green tint | `#F0F7F0` |
| Text | Near-black | `#1A1A2E` |
| Arrow / border | Dark grey | `#555555` |
| Background secondary | Soft grey | `#F3F4F6` |

### NLP / Language Models
- Primary: `#6C63FF` (periwinkle), Secondary: `#F6A623` (amber), Accent: `#50C878` (emerald)
- Group fill: `#F0EEFF` (lavender tint)

### Computer Vision
- Primary: `#00897B` (teal), Secondary: `#FF6B6B` (coral), Accent: `#FFC107` (amber)
- Group fill: `#E0F2F1` (teal tint)

### Reinforcement Learning / Agents
- Primary: `#3949AB` (indigo), Secondary: `#E53935` (red), Accent: `#43A047` (green)
- Group fill: `#E8EAF6` (indigo tint)
- Use cute 2D robot avatars for agents (flat design, rounded shapes)

### Federated / Systems
- Primary: `#546E7A` (blue-grey), Secondary: `#26A69A` (teal), Accent: `#EF6C00` (deep orange)
- Group fill: `#ECEFF1` (cool grey tint)

**Rule**: Never use more than 5 distinct colors in one diagram. Always assign colors semantically.

---

## 3. Typography

| Element | Font | Size | Weight | Case |
|---------|------|------|--------|------|
| Primary label (element name) | Inter / Helvetica | 12pt | Semibold | Title Case |
| Sub-label / description | Inter / Helvetica | 10pt | Regular | Sentence case |
| Group header | Inter / Helvetica | 9pt | Bold | ALL CAPS |
| Arrow label | Inter / Helvetica | 9pt | Regular | Sentence case |
| Equation / code inline | Courier New / Monospace | 10pt | Regular | — |

- **Text color**: `#1A1A2E` on white backgrounds; `#FFFFFF` on dark-filled elements
- **Never** use decorative, serif, or script fonts
- **Minimum** 11pt for any text that must be legible in a printed paper

---

## 4. Element Shapes & Styling

### Process / Module Box
- Shape: Rounded rectangle, corner radius 8–12px
- Fill: Domain primary color (for key modules) OR light group tint (for sub-modules)
- Border: 1.5–2px solid, same hue 20% darker than fill, or `#555555`
- Drop shadow: 3px x-offset, 3px y-offset, 8px blur, 12% black opacity
- Minimum size: 120×50px

### Data Store / Database
- Shape: Cylinder (standard database icon)
- Fill: Secondary color or light tint
- Label: centered below the cylinder

### Decision / Branch
- Shape: Diamond
- Fill: Accent color or white with accent border

### Input / Output Tokens
- Shape: Parallelogram or pill (oval with flat sides)
- Fill: Light grey `#E8E8E8` or domain tint

### Phase / Section Grouping
- Shape: Rounded rectangle, large, fills background of phase
- Fill: Very light domain tint (opacity 30–40% of primary)
- Border: 1.5px dashed, primary color at 50% opacity
- Header label: top-left corner, ALL CAPS, 9pt, primary color

### Neural Network Layer
- Represent as stacked rectangles or a matrix of circles (nodes)
- Color code by layer type: embedding=blue, attention=purple, FFN=green, output=orange

---

## 5. Arrows & Connections

| Type | Style | Color | Width | Arrowhead |
|------|-------|-------|-------|-----------|
| Primary data flow | Solid | `#555555` | 2px | Filled triangle |
| Feedback / iteration loop | Dashed (6px dash, 3px gap) | `#888888` | 1.5px | Open arrowhead |
| Optional / alternative path | Dotted | `#AAAAAA` | 1px | Small open |
| Gradient flow / backprop | Dashed orange | `#E8813A` | 1.5px | Filled triangle |
| Attention / interaction | Curved arc | Domain primary | 1.5px | Filled triangle |

- **Arrow routing**: prefer orthogonal (right-angle) routing; avoid diagonal lines where possible
- **Arrow labels**: add short 2–4 word labels for non-obvious connections, placed mid-arrow
- **Spacing**: arrows should not touch element borders — maintain 5–8px gap

---

## 6. Icons & Symbols

Use flat, outline-style icons with semantic meaning. Do not use 3D or photographic icons.

| Icon | Meaning | Style |
|------|---------|-------|
| ❄️ Snowflake | Frozen / non-trainable weights | Blue `#4A90D9`, 16px |
| 🔥 Flame | Trainable weights | Orange `#E8813A`, 16px |
| 🤖 Robot avatar | AI agent | Cute 2D flat, 48px, domain primary |
| 📄 Document | Input text / paper | Grey outline |
| 🖼️ Image frame | Image input/output | Teal outline |
| 🔄 Circular arrows | Iterative loop / self-improvement | Grey `#555555` |
| ⚙️ Gear | Configuration / training | Grey fill |
| 🗄️ Database cylinder | Data store / memory | Secondary color |

---

## 7. Layout Patterns

### Linear Pipeline (most common)
- Left to right, equal-width stages
- Stage boxes connected by arrows
- Phase groups as background rectangles under sets of stages

### Hierarchical Tree
- Top-to-bottom; parent centered above children
- Use elbow connectors (right-angle), not curves

### Circular / Iterative Loop
- Clockwise flow, 4–6 steps in a ring
- Loop arrow outside the ring connecting last to first step

### Side-by-side Comparison
- Two columns: "Baseline" vs "Ours"
- Subtle dividing line in the center (`#DDDDDD`, 1px dashed)
- Color-code the key difference: highlight "Ours" column with a light accent fill

### Multi-modal Input
- Fan in from left: multiple input types (text, image, audio) → converge to center module
- Each input type uses a distinct icon and color

---

## 8. What to AVOID

- ❌ No figure titles or captions inside the image
- ❌ No watermarks or signatures
- ❌ No photographic textures or background images
- ❌ No 3D effects or drop shadows heavier than 15% opacity
- ❌ No clip art or stock imagery
- ❌ No red/green combinations (colorblind accessibility)
- ❌ No more than 5 distinct colors
- ❌ No text smaller than 9pt
- ❌ No overlapping elements
- ❌ No orphaned arrows (every arrow must connect two elements)

---

## 9. Special Cases

### Transformer Architecture
- Represent attention heads as a grid of small colored squares
- Use purple (`#7B2D8B`) for attention layers, green (`#5BAD7A`) for FFN
- Positional encoding as a wave icon or diagonal hatching

### Diffusion / Score Matching
- Represent the forward noising process as a left-to-right gradient from image to noise cloud
- Use grey gradient `#CCCCCC` → `#888888` → `#444444` for increasing noise levels
- Reverse denoising arrows in blue

### Multi-Agent Systems
- Each agent as a colored rounded box with a small robot avatar icon
- Communication bus as a horizontal bar with bidirectional arrows to each agent
- Orchestrator / planner as a larger box at the top

### LoRA / Adapter Methods
- Show frozen weight matrix W as a large grey box with a lock icon
- Show adapter matrices A and B as small colored boxes attached to W's sides
- Use dashed border on adapter boxes to indicate they're added on top

---

*End of NeurIPS 2025 Diagram Style Guide — Pyxel Oracle Edition*
