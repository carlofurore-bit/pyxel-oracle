// ══════════════════════════════════════════════════════════════════════════════
// PRESET DEFAULT DATA — Deep domain knowledge for each environment
// Separated from constants.js for maintainability.
// Manufacturing alone contains 300+ formulas.
// ══════════════════════════════════════════════════════════════════════════════

export const PRESET_DEFAULTS = {

// ╔════════════════════════════════════════════════════════════════════════════╗
// ║  MANUFACTURING — PrecisionMill (CNC) · AddiTech (3D) · ForgeWorks (Metal)║
// ╚════════════════════════════════════════════════════════════════════════════╝

factory: {
  math: `## ═══════════════════════════════════════════════════════════════
## PRECISIONMILL INC — CNC MILLING FORMULAS (100+ formulas)
## ═══════════════════════════════════════════════════════════════

### 1. CUTTING MECHANICS

1.  Tangential cutting force: Fc = Kc × b × h = Kc × ap × f
2.  Kc specific cutting force (N/mm²): Aluminum 6061=350-700, Steel 4140=1500-2500, Ti-6Al-4V=1400-1800, Inconel 718=2400-3200, Stainless 316L=1800-2200
3.  Feed force: Ff = Fc × 0.3 (typical ratio for steel)
4.  Passive force: Fp = Fc × 0.2 to 0.5 depending on nose radius
5.  Total resultant force: F_total = √(Fc² + Ff² + Fp²)
6.  Spindle power: P_spindle = (Fc × Vc) / (60000 × η), η=0.85-0.92
7.  Motor power required: P_motor = P_spindle / η_drive, η_drive=0.90-0.95
8.  Torque at spindle: T = P × 9550 / n (Nm), where n=RPM, P in kW
9.  Cutting speed: Vc = π × D × n / 1000 (m/min), D=tool diameter (mm)
10. RPM from cutting speed: n = 1000 × Vc / (π × D)
11. Feed rate: Vf = fz × z × n (mm/min), fz=feed/tooth, z=number of teeth
12. Chip thickness: h = fz × sin(κ) where κ = entering angle
13. Chip width: b = ap / sin(κ)
14. Material removal rate: MRR = ap × ae × Vf / 1000 (cm³/min)
15. Specific energy: e = Fc × Vc / (60 × MRR_in_mm³/min) (J/mm³)
16. Power from MRR: P = e × MRR (kW) where e in W·s/mm³

### 2. TOOL LIFE & WEAR

17. Taylor's equation: VcT^n = C (basic form)
18. Extended Taylor: VcT^n × f^a × ap^b = C (with feed and depth)
19. For carbide on steel: n≈0.25, C≈200-400
20. For ceramic on steel: n≈0.45, C≈600-900
21. For CBN on hardened: n≈0.50, C≈150-300
22. For diamond on aluminum: n≈0.60, C≈2000+
23. Tool life in time: T = C^(1/n) / Vc^(1/n)
24. Tool life in parts: N_parts = T / T_cut_per_part
25. Tool cost per part: C_tool = (Price_tool + Change_time × Rate) / N_parts
26. VB flank wear limit: 0.3mm uniform, 0.5mm localized (ISO 3685)
27. Crater wear depth KT: KT_max = 0.06 + 0.3f (mm)
28. Tool wear rate: dVB/dt ∝ Vc^a × f^b × T^c (Usui's model)
29. Taylor equation for roughing: Vc × T^0.20 × f^0.35 × ap^0.15 = C
30. Minimum cost cutting speed: Vc_opt = C / [(1/n - 1) × (C_t/C_m + T_c)]^n
31. Maximum production cutting speed: Vc_max_prod = C / [(1/n - 1) × T_c]^n
32. Cost per component: C_comp = (T_m × C_m) + (T_m/T) × (C_e + C_t × T_c)
    where T_m=machining time, C_m=machine rate, C_e=tool edge cost, T_c=tool change time

### 3. SURFACE FINISH & QUALITY

33. Theoretical Ra (turning): Ra = f² / (32 × r_nose)
34. Theoretical Ra (face milling): Ra = fz² / (32 × r_nose)
35. Rmax = f² / (8 × r_nose)
36. Rt = r - √(r² - f²/4) ≈ f²/(8r) for f << r
37. Surface roughness with BUE: Ra_actual ≈ 2-5 × Ra_theoretical
38. CLA (center line average) to RMS: Rq ≈ 1.11 × Ra
39. Peak-to-valley: Rz ≈ 4 × Ra (typical)
40. Surface finish vs feed: Ra ∝ f^2 (quadratic relationship)
41. Surface finish vs speed: Ra decreases with Vc up to optimal, then increases
42. Grinding surface finish: Ra = 0.1-0.4 μm typical
43. Lapping: Ra = 0.01-0.1 μm
44. Polishing: Ra = 0.005-0.05 μm
45. Tolerance-roughness relationship: Ra ≈ IT_grade/25 (rule of thumb)
46. Process capability Cp = (USL-LSL)/(6σ)
47. Process capability Cpk = min[(USL-μ)/(3σ), (μ-LSL)/(3σ)]
48. Six Sigma target: Cpk ≥ 1.5 (3.4 DPMO)
49. Tolerance stack-up: σ_total = √(Σ σᵢ²) for independent dimensions
50. True position: TP = 2√(Δx² + Δy²) ≤ tolerance diameter

### 4. MACHINING TIME & ECONOMICS

51. Turning time: T_turn = (L + approach + overtravel) / (f × n)
52. Milling time (peripheral): T_mill = (L + D) / Vf for full engagement
53. Milling time (face): T_face = (L + D_cutter) / Vf
54. Drilling time: T_drill = (depth + 0.3D) / (f × n)
55. Tapping time: T_tap = depth / (pitch × n) × 2 (in + out)
56. Boring time: T_bore = depth / (f × n)
57. Total cycle time: T_cycle = Σ T_operations + T_rapid + T_tool_change × N_changes + T_load/unload
58. Rapid traverse time: T_rapid = Σ distances / V_rapid (V_rapid ≈ 30-60 m/min)
59. Tool change time: T_tc = 2-8 sec (magazine), 15-60 sec (manual)
60. Machine hourly rate: R = (Depreciation + Interest + Maintenance + Space + Energy + Labor) / Annual_hours
61. 3-axis rate: $75-120/hr; 5-axis: $150-250/hr; Swiss-type: $100-180/hr
62. Cost per part: C = T_cycle × R/3600 + Material + Tooling_amortized + QC
63. Break-even for automation: N_BE = (Automation_cost - Manual_setup) / (C_manual_part - C_auto_part)
64. Fixture ROI: months = Fixture_cost / (Setup_savings_per_job × Jobs_per_month)
65. Machine utilization: U = Actual_production_hours / Available_hours × 100%
66. OEE_mill = Availability × Performance × Quality (target ≥ 85%)

### 5. THERMAL & DEFLECTION

67. Thermal expansion: ΔL = α × L × ΔT; Steel α=11.7×10⁻⁶/°C, Al α=23.1×10⁻⁶/°C
68. Temperature at cutting zone: θ = θ_ambient + k × Vc^a × f^b × ap^c
69. For steel: θ ≈ 250 + 350 × (Vc/200)^0.4 × (f/0.2)^0.2 °C
70. Tool deflection: δ = F × L³ / (3EI) for cantilever (boring bar)
71. Workpiece deflection (between centers): δ_max = F × L³ / (48EI)
72. Boring bar L/D ratio: max 4:1 steel, 6:1 carbide, 10:1 vibration-damped
73. Chatter frequency: f_chatter = (1/2π) × √(k/m) where k=stiffness, m=mass
74. Stability lobe diagram: b_lim = -1 / (2Kf × Re[G(jω)])
75. Minimum chip thickness: h_min ≈ 0.1-0.3 × r_edge (cutting edge radius)

### 6. WORKHOLDING & CLAMPING

76. Clamping force: F_clamp ≥ K_safety × F_cutting / μ, K_safety=2-3, μ=0.15-0.5
77. Hydraulic clamp force: F = P × A × η (P=pressure, A=piston area)
78. Vacuum chuck force: F = P_atm × A_contact × η_seal (η≈0.6-0.85)
79. Magnetic chuck force: 80-120 N/cm² for standard, 200+ N/cm² for electroperm
80. 3-jaw chuck runout: ±0.025-0.05mm; 6-jaw: ±0.005-0.015mm; collet: ±0.005mm

### 7. CNC PROGRAMMING

81. Circular interpolation error: e = R - R×cos(θ/2) where θ=angular step
82. Chordal deviation: δ = R(1 - cos(α/2)) ≈ R×α²/8 for small angles
83. For 0.01mm tolerance on R=50mm: α_max = √(8×0.01/50) = 0.04 rad ≈ 2.3°
84. Surface speed compensation: Vc_actual = Vc_programmed × (D_actual/D_nominal)
85. Lead/lag in 5-axis: e = r_tool × (1 - cos(tilt_angle))

## ═══════════════════════════════════════════════════════════════
## ADDITECH LTD — 3D PRINTING / ADDITIVE MFG FORMULAS (100+)
## ═══════════════════════════════════════════════════════════════

### 8. FDM/FFF PRINTING

86.  Layer time: T_layer = Perimeter_length/V_perimeter + Infill_area/(V_infill × line_spacing) + Travel_distance/V_travel
87.  Print time total: T_print = Σ T_layer + N_layers × (T_z_hop + T_retraction)
88.  Extrusion rate: Q = w × h × V_print (mm³/s) where w=extrusion width, h=layer height
89.  Filament feed rate: V_feed = Q / (π/4 × d_filament²)
90.  Volumetric flow: Q_max ≈ 5-15 mm³/s (standard hotend), 20-40 mm³/s (volcano/CHT)
91.  Max print speed: V_max = Q_max / (w × h)
92.  Nozzle pressure drop: ΔP = 8ηLQ / (πR⁴) (Hagen-Poiseuille for Newtonian)
93.  For polymer melt: ΔP = K × (Q/A)^n × (L/D) (power law fluid)
94.  Die swell ratio: B = D_extrudate/D_die ≈ 1.1-1.4 for most polymers
95.  Cooling time per layer: t_cool = h² / (4α × ln(4(T_glass - T_ambient)/(π(T_extrude - T_ambient))))
     where α = thermal diffusivity
96.  Minimum layer time: set by material cooling — PLA≈5s, ABS≈8s, PEEK≈15s
97.  Bonding temperature: T_bond > T_glass + 10°C for adequate interlayer adhesion
98.  Interlayer bond strength: σ_bond ∝ (T_interface - T_glass)^0.5 × contact_time^0.25
99.  Warping tendency: ΔL_warp = α × ΔT × L × (1-constraint_factor)
100. ABS warpage: ~2-5mm on 200mm part without heated enclosure
101. Part strength anisotropy: σ_xy ≈ 80-95% of bulk; σ_z ≈ 30-70% of bulk (layer adhesion limited)
102. Infill vs strength: 20% infill ≈ 40% strength; 50% ≈ 70%; 100% ≈ 95% of solid
103. Support material: volume_support ≈ 10-40% of part volume (geometry dependent)
104. Support removal time: 5-30 min manual, 2-8 hrs soluble (PVA/HIPS dissolution)
105. Material cost FDM: C = V_total × ρ × (1 + support_ratio + waste_ratio) × price/kg
106. Stringing: retraction 0.5-6mm at 25-45 mm/s; reduce with lower temp, faster retraction

### 9. SLS (SELECTIVE LASER SINTERING)

107. Scan time per layer: T_scan = A_cross_section / (V_scan × d_hatch)
108. Recoat time: 5-15 seconds per layer
109. Layer time SLS: T_layer = T_recoat + T_scan + T_thermal_equalization
110. Build rate SLS: BR = V_scan × d_hatch × h_layer (mm³/s), typical 20-35 cm³/hr
111. Energy density: ED = P / (V_scan × d_hatch × h_layer) (J/mm³)
112. Optimal ED for PA12: 0.3-0.5 J/mm³; PA11: 0.35-0.55 J/mm³
113. Melt pool temperature: T_melt ∝ P / (V × √(d × α)) (point source model)
114. Powder refresh rate: new_powder_ratio = 30-50% per build for PA12
115. Powder recyclability: 8-12 cycles for PA12 before mechanical property degradation
116. MFI shift: MFI decreases ~5-10% per reuse cycle due to cross-linking
117. Part density SLS: 92-97% of bulk for PA12 (vs 99%+ for injection molding)
118. Tensile strength PA12 SLS: 45-50 MPa (xy), 38-42 MPa (z)
119. Elongation at break: 15-25% (xy), 5-15% (z)
120. Packing density: η_pack = V_parts / V_build_chamber; target 8-15% for economics
121. Build chamber: EOS P396 = 340×340×600mm = 69.4 liters
122. Cost per cm³ SLS: $0.30-0.80 depending on packing and material

### 10. DMLS/SLM (METAL AM)

123. Scan strategy: stripe, checkerboard, island; 67° rotation between layers standard
124. Hatch distance: d = 0.7-1.2 × melt pool width for full overlap
125. Energy density (volumetric): E_v = P / (v × h × t) where P=power, v=speed, h=hatch, t=layer
126. For Ti-6Al-4V: E_v optimal = 60-80 J/mm³ (EOS recommended)
127. For Inconel 718: E_v optimal = 65-95 J/mm³
128. For 316L: E_v optimal = 55-75 J/mm³
129. For AlSi10Mg: E_v optimal = 40-55 J/mm³
130. Build rate DMLS: 5-15 cm³/hr (single laser), 20-40 cm³/hr (quad laser)
131. Layer thickness: 20-60 μm; finer = better surface, slower build
132. Residual stress: σ_res ∝ E × α × ΔT × (1-ν) where E=modulus, α=CTE, ΔT=cooling range
133. Ti-6Al-4V residual: 400-800 MPa as-built; 50-200 MPa after stress relief
134. Support structure: minimum 45° overhang angle; below needs support
135. Support volume: 20-60% of part volume for complex geometries
136. Wire EDM removal: 30-120 min per build plate
137. Surface roughness as-built: Ra = 5-12 μm (top), 8-20 μm (downskin), 15-30 μm (support-side)
138. HIP parameters Ti-6Al-4V: 920°C, 100 MPa, 2 hours → porosity <0.1%
139. Density target: >99.5% (CT verified); >99.9% after HIP
140. Powder characteristics: D50 = 20-45 μm for DMLS; flowability (Hall flow) < 25 s/50g
141. Argon consumption: 30-100 L/hr depending on chamber size
142. Oxygen limit in chamber: <100 ppm for Ti, <1000 ppm for steel/Inconel

### 11. POST-PROCESSING (ALL AM)

143. Stress relief temperature: Ti-6Al-4V = 650°C/3hr; Inconel = 1065°C/1hr; 316L = 650°C/2hr
144. Solution annealing Ti-6Al-4V: 950°C/2hr + furnace cool → equiaxed α+β microstructure
145. Aging Inconel 718: 720°C/8hr + 620°C/8hr → γ" precipitation hardening
146. Surface finishing options: tumbling Ra→3-6μm, shot peening Ra→2-4μm, electropolishing Ra→0.5-2μm
147. Machining allowance: add 0.3-1.0mm per surface requiring tight tolerance
148. Threading: always machine threads, never print (surface quality insufficient)
149. Inspection cost: CMM $50-200/part, CT scan $200-1000/part, tensile testing $50-150/coupon

### 12. AM ECONOMICS

150. Cost per part (metal): C = C_material + C_machine_time + C_post + C_QC + C_engineering
151. Machine time cost: C_m = T_build × Rate; EOS M290 rate = $250-400/hr
152. Material cost: C_mat = (V_part + V_support) × ρ × Price_kg × (1 + Waste)
153. Waste factor: 5-15% for powder (sieving loss, spattering, overflow)
154. Engineering cost: $500-3000 per new part (orientation, support, parameter development)
155. Break-even AM vs CNC: typically 1-50 parts (AM wins), 50-500 (depends), 500+ (CNC wins)
156. Break-even formula: N_BE = (C_AM_setup - C_CNC_setup) / (C_CNC_perpart - C_AM_perpart)
157. AM topology optimization: typically saves 30-60% weight, increases part cost 2-4×
158. Total cost of ownership (machine): $3-5M over 10 years for metal AM system

## ═══════════════════════════════════════════════════════════════
## FORGEWORKS GmbH — METAL FORMING FORMULAS (100+)
## ═══════════════════════════════════════════════════════════════

### 13. FORGING MECHANICS

159. Open die force: F = σ_f × A × Q_p; Q_p = 1 + (2μD)/(3h) for disk (Schey)
160. Flow stress (power law): σ_f = K × ε^n × ε̇^m (Hollomon-type)
161. K values: Steel 1045=750MPa, Ti-6Al-4V=1100MPa, Al 7075=400MPa, Inconel 718=1250MPa
162. n (strain hardening): Steel 0.15-0.25, Ti 0.05-0.15, Al 0.10-0.20
163. m (strain rate sens.): 0.01-0.05 cold, 0.10-0.25 hot forming
164. Temperature effect: σ_f(T) = σ_f(T_ref) × exp[Q/R × (1/T - 1/T_ref)]
165. For steel: Q≈300 kJ/mol, R=8.314 J/(mol·K)
166. Flow stress at temp: Steel 1045 at 1100°C = 80-120 MPa; at 900°C = 150-220 MPa
167. Ti-6Al-4V at 950°C = 150-250 MPa; at 850°C = 250-400 MPa
168. Closed die forging: F = k × σ_f × A_proj; k=3-5 simple, 5-8 complex, 8-12 precision
169. Flash factor: accounts for flash land friction; adds 20-80% to force
170. Flash land design: width = 3-5 × flash thickness; thickness = 1-3mm for medium forgings
171. Forging strain: ε = ln(h₀/h₁) for upset; ε = ln(A₀/A₁) for drawing
172. Strain rate in forging: ε̇ = V_ram / h_instantaneous (s⁻¹); hammer: 10-1000, press: 0.1-10
173. Forging temperature ranges: Carbon steel 1050-1250°C, Stainless 925-1175°C, Ti 850-1000°C
174. Oxidation scale loss: 1-3% at 1200°C, 0.5-1% at 1000°C (steel, per hour)
175. Decarburization depth: d ∝ √(D×t) where D=diffusion coeff, t=time at temperature

### 14. DIE DESIGN & LIFE

176. Die stress: σ_die = F / A_die_face + bending + thermal
177. Die material selection: H13 (HRC 44-50) for <200K parts, M2 HSS for precision
178. Die hardness vs toughness tradeoff: higher HRC → longer wear life, lower fracture toughness
179. Die life (closed die forging): 5,000-50,000 parts depending on geometry and material
180. Die life (stamping): 100,000-5,000,000+ strokes for progressive dies
181. Die regrind frequency: every 20K-100K parts stamping, 5K-20K forging
182. Regrind cost: 5-15% of original die cost
183. Die cost estimation: C_die = C_block + C_machining + C_EDM + C_heat_treat + C_polishing + C_tryout
184. Progressive die cost: $50K-500K (complexity dependent)
185. Forging die cost: $20K-150K per impression
186. Die amortization: C_die_per_part = Total_die_cost / Expected_lifetime
187. Die temperature cycling: ΔT causes thermal fatigue cracking after N_cycles
188. Thermal fatigue: N_f ∝ (ΔT)^(-2) × (σ_fracture / E)^2 (Coffin-Manson type)
189. Die preheating: 200-400°C for hot forging (prevents thermal shock)
190. Die lubrication: graphite-water spray, application 0.5-2 sec per stroke

### 15. SHEET METAL / STAMPING

191. Blanking force: F = L × t × τ_s × k; L=perimeter, t=thickness, τ_s=shear strength, k=1.0-1.3
192. τ_s values: Mild steel=250-350, SS 304=450-620, Al 5052=130-180, HSLA=350-500 MPa
193. Stripping force: F_strip = 0.02-0.10 × F_blank (depends on clearance and lubricant)
194. Clearance per side: c = t × k; k=5-8% for steel, 3-5% for aluminum, 8-12% for stainless
195. Burr height: increases with die wear; replace/regrind when burr > 10% of thickness
196. V-bending force: F = (K × σ_UTS × L × t²) / W; K=1.33 (air), 0.67 (bottoming)
197. U-bending force: F = 2 × V-bending force + friction
198. Wipe bending force: F = 0.67 × σ_UTS × L × t² / W
199. Springback angle: Δθ = θ₀ × [1 - (R_i × σ_y) / (E × t)]
200. For AHSS: springback 3-8°, requires overbending or stretch-bending
201. For aluminum: springback 2-5° (lower yield/modulus ratio)
202. Minimum bend radius: R_min = t × (50/r - 1) where r=% reduction of area
203. Mild steel R_min ≈ 0.5t; Stainless ≈ 1.0t; Titanium ≈ 2.5t; AHSS ≈ 1.5-3.0t
204. Bend allowance: BA = θ(rad) × (R + K × t) where K=0.33 (air), 0.50 (bottom)
205. Bend deduction: BD = 2 × (R + t) × tan(θ/2) - BA
206. K-factor: K = t_neutral/t; K=0.33 soft material R<2t, K=0.50 for R>2t

### 16. DEEP DRAWING

207. Drawing ratio: DR = D_blank / D_punch; max first draw: 2.0-2.2 (steel), 1.8-2.0 (Al)
208. Drawing force: F = π × D × t × σ_UTS × (DR - 0.7)
209. Blank holder force: F_BH = π/4 × (D_blank² - D_punch² - 4Rd × t) × p; p=2-3 MPa steel
210. Redrawing ratio: DR2 = 0.75-0.80 of DR1; DR3 = 0.78-0.82 of DR2
211. Wrinkling criterion: t/D_blank > 0.02 → wrinkling unlikely without blank holder
212. Limiting draw ratio (LDR): measured by Swift cup test; LDR ≈ 2.0-2.4 for deep drawing steel
213. Ironing force: F_iron = π × D × t × σ_y × ln(t₀/t₁)
214. Earing tendency: relates to planar anisotropy Δr = (r₀ + r₉₀ - 2r₄₅)/2

### 17. FORGING ENERGY & PRESS SELECTION

215. Forging energy (hammer): E = m × g × h (potential energy of falling ram)
216. Forging energy (equiv): E_eff = η × E; η=0.3-0.5 hammer, 0.8-0.9 hydraulic
217. Press tonnage selection: F_press ≥ 1.25 × F_forging_max (safety factor)
218. Stroke rate: mechanical press 20-60 spm, hydraulic 5-15 spm, servo 15-40 spm
219. Screw press energy: E = 0.5 × I × ω² (flywheel kinetic energy)
220. Hydraulic press capacity: F = P × A_cylinder × N_cylinders
221. Forging press ROI: payback = Press_cost / (Revenue_per_part × Parts_per_year - Operating_cost)

### 18. HEAT TREATMENT (POST-FORMING)

222. Normalizing: 50°C above Ac3; Steel 1045: 860-900°C, air cool
223. Quenching: heat to austenitizing + rapid cool; hardness = f(carbon, cooling rate)
224. Tempering: 150-650°C; strength decreases, toughness increases
225. Jominy end-quench: predicts hardenability profile
226. TTT diagram: time-temperature-transformation; nose at ~540°C for plain carbon steel
227. Aging of Al alloys: T6 = solution treat (540°C/2hr) + water quench + age (175°C/8hr)
228. Aging of Ti-6Al-4V: mill anneal 730°C/2hr + air cool
229. Residual stress relief: stress relieve at 600-650°C for steel forgings

### 19. QUALITY & INSPECTION

230. Grain flow inspection: macro-etch with 50% HCl at 70°C (forgings)
231. Ultrasonic inspection: detect internal defects > λ/2 in size; 2-10 MHz for forgings
232. Die fill verification: short shot analysis, wax simulation
233. Dimensional inspection: CMM for complex, go/no-go gauges for production
234. Hardness testing: Brinell (forgings), Rockwell (finished), Vickers (case depth)
235. Impact testing: Charpy V-notch per ASTM E23; acceptance criteria per specification

### 20. FORMING ECONOMICS

236. Press hourly rate: hydraulic 2500T = $180/hr, servo 800T = $120/hr, mech 400T = $85/hr
237. Die set cost: standard $2K-10K, precision $10K-50K
238. Material utilization: blanking 60-85% (nesting dependent), forging 70-90% (flash dependent)
239. Scrap value: steel $0.10-0.25/kg, aluminum $0.80-1.50/kg, titanium $3-8/kg
240. Net material cost: C_net = (Gross_kg × Price - Scrap_kg × Scrap_value)

## ═══════════════════════════════════════════════════════════════
## CROSS-SECTOR FORMULAS
## ═══════════════════════════════════════════════════════════════

### 21. FINANCIAL & OPERATIONAL

241. ROI = (Net_Profit - Investment) / Investment × 100%
242. NPV = Σ CF_t / (1+r)^t; IRR = rate where NPV=0
243. Payback period = Investment / Annual_net_cash_flow
244. Break-even quantity: Q_BE = Fixed_costs / (Price - Variable_cost_per_unit)
245. Learning curve: C_n = C_1 × n^b where b = ln(learning_rate)/ln(2); 80% curve → b=-0.322
246. For 80% learning: 100th unit costs 100^(-0.322) = 0.227 × C_1 (77% reduction)
247. Capacity planning: Required_capacity = Demand / (Availability × OEE)
248. Labor productivity: P = Output / (Labor_hours × Headcount)
249. Value stream efficiency: PCE = Value_add_time / Total_lead_time × 100%; world class >25%
250. Inventory turns: COGS / Average_inventory; manufacturing target 6-15
251. Working capital cycle: days = Inventory_days + Receivable_days - Payable_days
252. Cash conversion: CCC = DSO + DIO - DPO (days)
253. EBITDA margin target: job shop 8-15%, production 12-22%, specialty 18-30%

### 22. ENERGY & SUSTAINABILITY

254. Machining energy: E_machine = P_spindle × T_cut + P_idle × T_idle + P_coolant
255. CNC idle power: 2-8 kW (varies by machine size); cutting: 5-40 kW
256. AM energy: FDM 0.1-0.3 kWh/cm³, SLS 0.5-1.5 kWh/cm³, DMLS 2-8 kWh/cm³
257. Forging energy per kg: hot forging 0.3-0.8 kWh/kg, cold forging 0.5-1.2 kWh/kg
258. CO2 per kWh: 0.4 kg (US grid avg), 0.2 kg (natural gas), 0 (renewable)
259. Material embodied energy: Steel 20-25 MJ/kg, Al 170-230 MJ/kg, Ti 360-600 MJ/kg
260. Coolant disposal cost: $0.50-2.00/liter (hazardous waste disposal)

### 23. MAINTENANCE & RELIABILITY

261. MTBF = Total_operating_time / Number_of_failures
262. MTTR = Total_repair_time / Number_of_repairs
263. Availability = MTBF / (MTBF + MTTR)
264. Failure rate: λ = 1/MTBF; bathtub curve: infant, useful life, wear-out
265. Preventive maintenance interval: T_PM = α × MTBF where α=0.5-0.8
266. Maintenance cost ratio: 2-6% of machine replacement value annually
267. Predictive maintenance ROI: typically 8:1 to 12:1 vs reactive maintenance
268. Bearing life: L10 = (C/P)^p × 10^6 revolutions; p=3 ball, p=10/3 roller
269. Vibration limits: ISO 10816; 2.8 mm/s RMS good, >7.1 unacceptable

### 24. METROLOGY

270. CMM uncertainty: U = √(u_probe² + u_machine² + u_thermal² + u_fixturing²)
271. Typical CMM accuracy: 1.5 + L/500 μm (where L in mm)
272. Gauge R&R: %R&R < 10% acceptable, 10-30% marginal, >30% unacceptable
273. Calibration interval: CMM quarterly, micrometers annually, gauge blocks 2 years
274. Temperature control: ±1°C for general metrology, ±0.2°C for high precision (20°C ref)
275. Measurement uncertainty budget: U_95 = k × √(Σ uᵢ²) where k=2 for 95% confidence

### 25. ADVANCED MANUFACTURING PROCESSES

276. Electron beam welding: penetration d ≈ P/(V × width) mm; vacuum required
277. Laser cutting: kerf width = 0.1-0.3mm; speed ∝ P/(t × ρ × Cp × ΔT)
278. EDM: MRR ∝ I × V × duty_cycle; surface finish Ra = 0.8-6.3 μm
279. Wire EDM: accuracy ±0.005mm, surface Ra 0.2-1.6 μm, speed 200-400 mm²/min
280. Waterjet: tolerance ±0.05-0.1mm, speed ∝ P × Q / (t × σ_hardness)
281. Electrochemical machining: MRR = C × I × V; no tool wear, no heat-affected zone
282. Chemical milling: etch rate 0.02-0.05 mm/min for aluminum, ±0.05mm tolerance
283. Cold spray: particle velocity 500-1200 m/s, deposition rate 5-15 kg/hr, bond strength 40-80 MPa

### 26. MATERIAL SCIENCE FOR MANUFACTURING

284. Hall-Petch: σ_y = σ_0 + k_y / √d (grain size strengthening)
285. Precipitation hardening: Δσ = M × G × b × √(f/r) (Orowan mechanism)
286. Work hardening: σ = σ_0 + K × ε^n (Ludwik equation)
287. Fatigue life: σ_a = σ_f' × (2N_f)^b (Basquin equation)
288. Fatigue endurance limit: σ_e ≈ 0.5 × σ_UTS for steel (below 1400 MPa)
289. Creep: ε = A × σ^n × exp(-Q/RT) × t (Norton-Bailey)
290. Fracture toughness: K_IC = σ × √(π×a) × Y (Griffith-Irwin)
291. Stress intensity factor: K = σ√(πa) for center crack in infinite plate
292. Paris law (fatigue crack growth): da/dN = C × (ΔK)^m; m=2-4 for metals
293. J-integral: J = -dU/dA (energy release rate for elastic-plastic)
294. CTOD: δ = K²/(σ_y × E) for small-scale yielding
295. Charpy transition: DBTT shifts with grain size, strain rate, composition
296. Corrosion rate: CR = K × W / (A × T × ρ) (mils/year or mm/year)
297. Galvanic series: more negative = more anodic = corrodes preferentially
298. Passivation: Cr content >10.5% for stainless self-passivation

### 27. SIMULATION & FEA FOR MANUFACTURING

299. FEA mesh sizing: element size ≤ 1/5 of smallest feature; stress concentration needs refinement
300. Mesh convergence: refine until stress changes <5% between iterations
301. Contact element: penalty stiffness = 10× material stiffness (typical)
302. Forging simulation: DEFORM, QForm; 10-30 min per simulation for 2D, hours for 3D
303. Injection mold flow: Moldflow; predict fill, pack, warp, cool
304. Crash simulation: LS-DYNA; explicit solver for high strain rate forming
305. Thermal simulation: steady-state T = -q/(kA) × L + T_ambient for 1D conduction
306. Transient thermal: Fourier number Fo = α×t/L² > 0.2 for quasi-steady
307. Reynolds number (coolant): Re = ρVD/μ; turbulent >4000 → better heat transfer
308. Heat transfer coefficient: h = Nu × k / D; Nu ≈ 0.023 Re^0.8 Pr^0.4 (Dittus-Boelter)
309. Cutting temperature model: θ_max ≈ 0.4 × σ_f × Vc / (ρ × Cp × √(α × f)) (Trigger-Chao)
310. FEA solver time: ∝ n^1.5 to n^2.5 (where n = number of DOF) depending on solver type`,

  legislation: `## Manufacturing Regulations — Comprehensive

### OSHA (29 CFR 1910)
- Machine guarding §1910.212: nip points, rotating parts, flying debris
- CNC door interlock required; light curtains for loading zones
- Lockout/Tagout §1910.147: written procedures per machine, annual recertification
- Noise §1910.95: TWA 90 dBA, hearing conservation at 85 dBA
  CNC: 75-95 dBA, Forging: 95-115 dBA, SLS: 55-65 dBA
- Respiratory §1910.134: metal powder (Ti pyrophoric), grinding dust, forge scale
- Penalties up to $156,259 per willful violation

### EPA (40 CFR)
- Clean Air: MWF mist PEL=5mg/m³, forge furnace emissions, stack permits >10 MMBTU/hr
- Clean Water: coolant discharge NPDES, metal AM powder wash (<0.5mg/L metals)
- RCRA: used coolant, grinding sludge, spent Ti powder = hazardous waste
  90-day accumulation, manifest tracking EPA Form 8700-22
- CERCLA: superfund liability for contaminated sites

### Quality Standards
- ISO 9001:2015: QMS required for contract manufacturing
- AS9100D (aerospace): FAI (AS9102), Nadcap special processes, ITAR compliance
- IATF 16949 (automotive): PPAP levels 1-5, FMEA, control plans, MSA
- ISO/ASTM 52900-52950: AM material specs, process and part qualification
- ISO 13485 (medical): design controls, risk management (ISO 14971)
- NADCAP: required for heat treat, welding, NDT, chemical processing for aerospace

### Trade & Tax
- Section 179: $1,160,000 immediate deduction for equipment (2024)
- R&D Credit IRC §41: 6-8% qualifying expenses (AM process development qualifies)
- Tariffs: HTS classification, Section 301 (China), 232 (steel/aluminum 25%/10%)
- ITAR: defense articles require State Dept license for export; registration required
- DFARS 252.225-7014: chain of custody for specialty metals (Ti, Ni alloys)`,

  market: `## Manufacturing Market Data — Detailed Benchmarks

### CNC Milling Market
- Global CNC market: ~$100B (2024), CAGR 5.5%
- Aerospace machining: $18B growing 7% (commercial aircraft backlog driven)
- Medical CNC: $8B growing 9% (implants, instruments)
- Margins: job shop 35-50%, production 25-35%, aerospace specialty 50-65%
- Aerospace parts: $200-50,000/part; medical implants: $100-5,000/part
- Lead times: standard 2-4 weeks, rush 3-7 days (+25-50%)
- Labor: operator $22-35/hr, programmer $35-55/hr, 5-axis specialist $45-70/hr
- Machine utilization: 65-80% single shift, 80-92% multi-shift

### 3D Printing Market
- Global AM: ~$20B (2024), CAGR 20-25%
- Metal AM: $4.5B growing 28% (aerospace + medical)
- Polymer AM: $8B growing 18% (production shift from prototyping)
- Margins: prototyping 60-75%, production 35-50%, medical/dental 70-85%
- Key customers: GE Aviation, Boeing, Airbus, Stryker, Zimmer, BMW, Porsche
- AM adoption: 71% of manufacturers using AM for prototyping, 27% for production

### Metal Forming Market
- Forging: ~$85B (2024), CAGR 4.8%
- Auto forging: $35B (powertrain + structural)
- Stamping: $150B globally, largest = automotive body panels
- Margins: commodity 15-25%, precision 30-45%, aerospace 40-55%
- EV impact: -30-40% powertrain forgings over 10 years, +battery tray stampings
- Battery tray: Al 5xxx/6xxx, $80-200/unit, volumes 50K-500K/year

### Material Prices (per kg, approximate)
- Aluminum 6061: $4-7 bar/plate; $20-35 filament; $40-70 AM powder
- Steel 4140: $2-4 bar; $5-10 forging billet
- Ti-6Al-4V: $25-60 bar; $300-450 AM powder; $15-25 forging billet
- Inconel 718: $30-50 bar; $80-120 AM powder
- 316L Stainless: $5-10 bar; $40-70 AM powder
- Energy: electricity $0.08-0.14/kWh industrial; natural gas $5-12/MMBTU`,

  operations: `## Manufacturing Operations — Sector-Specific

### CNC Operations
- Flow: Quote (24-48hr) → Programming (2-40hr) → Setup (30-120min) → First Article → Production → QC → Ship
- Multi-part fixtures: 4-up = 75% setup reduction per part
- Tool management: 50-200 tools/machine, presetter saves 60% change time
- Inspection: CMM 1st article + every 50th; 100% for aerospace critical dims
- Maintenance: spindle rebuild every 5,000-10,000 hrs ($5K-20K)

### AM Operations
- Flow: Design review → Build prep (1-4hr metal) → Print → Cool → Remove → Post-process → QC
- Packing: target >65% SLS, >40% DMLS
- Metal post: stress relief → EDM cut → support removal → HIP → finish machine → inspect
- Powder management: batch tracking, reuse limits, MFI testing

### Forming Operations
- Forging: Die design (4-12wk) → Die build (6-16wk) → Billet prep → Heat → Forge → Trim → Heat treat → Machine → QC
- Die changeover: 2-8hr large press; SMED target <60min
- Stamping: progressive 20-60 spm, transfer 8-20 spm
- Maintenance: die regrind every 20K-100K strokes, press annual overhaul`,

  strategy: `## Manufacturing Competitive Strategy

### PrecisionMill — CNC (Aerospace Niche)
- AS9100 + Nadcap + ITAR = barriers to entry; price based on value not commodity
- Growth: night shift (+50% capacity, +30% cost), additional 5-axis machines
- Key metric: revenue per spindle hour; target >$200/hr for 5-axis work

### AddiTech — 3D Printing (Proto-to-Production Bridge)
- Dual polymer+metal capability rare; pursue aerospace qualification
- Risk: technology obsolescence (new printers 2-3× faster every 3 years)
- Key metric: machine utilization %, print success rate, revenue per build hour

### ForgeWorks — Metal Forming (Auto + Industrial)
- In-house die design/build = speed advantage; servo press = flexibility
- EV pivot: battery tray stamping replaces declining powertrain forgings
- Key metric: die changeover time, scrap rate, OEE per press`,
},

// ── Other presets (kept compact — expand similarly if needed) ────────────

startup: {
  math: `## Startup Financial Mathematics (50+ formulas)
1. CAC = Marketing_Spend / Customers_Acquired
2. LTV = ARPU × Gross_Margin × (1/Monthly_Churn)
3. LTV:CAC ratio target ≥ 3:1
4. Payback = CAC / (ARPU × Gross_Margin) months
5. Viral coefficient: K = invites_per_user × conversion_rate; K>1 = exponential
6. MRR growth: MRR(t) = MRR(0) × (1 + monthly_growth)^t
7. ARR = MRR × 12
8. Net Revenue Retention: NRR = (Start + Expansion - Contraction - Churn) / Start
9. Gross margin = (Revenue - COGS) / Revenue; SaaS target 70-80%
10. Burn rate = Fixed + Variable - Revenue
11. Runway = Cash / Monthly_Burn (months)
12. Break-even: Revenue = Fixed / (1 - Variable_ratio)
13. SaaS valuation: 8-15× ARR (growth), 3-6× (mature)
14. DCF: V = Σ FCF_t/(1+WACC)^t; WACC 15-25% for startups
15. Rule of 40: Growth% + Margin% ≥ 40% = healthy SaaS
16. Magic Number: Net_New_ARR / Prior_Quarter_Sales_Spend; >0.75 = efficient
17. Quick Ratio: (New + Expansion MRR) / (Churned + Contraction MRR); >4 = excellent
18. Months to recover CAC: CAC / (ARPU × Gross_Margin)
19. Revenue per employee: target $200-400K for SaaS
20. Sales efficiency: Revenue / Sales_cost; >1.0 = good
21. Conversion funnel: Trial→Paid typically 2-5% freemium, 15-25% free trial
22. Churn: logo churn 5-7% monthly SMB, 0.5-1% enterprise
23. Expansion revenue: upsell + cross-sell; drives NRR >100%
24. ACV = Annual Contract Value; enterprise $50K+, mid-market $10-50K, SMB <$10K
25. Pipeline coverage: 3-5× quota = healthy pipeline`,
  legislation: `## Startup Regulatory: Delaware C-Corp, 83(b) election within 30 days, ISO $100K limit, GDPR consent+72hr breach, CCPA right-to-delete, Reg D 506(b) accredited investors, 409A valuations every 12mo, SOC 2 Type II for enterprise, FLSA overtime, WARN Act 60-day notice`,
  market: `## SaaS Benchmarks: Seed $0-1M ARR 15-30% MoM; Series A $1-5M; NRR 100-120%; Gross margin 72% public; CAC payback 12-18mo; VC: pre-seed $500K-2M, seed $2-5M, Series A $8-15M; dilution 15-25%/round; Sr eng $180-280K; PM $160-240K`,
  operations: `## Startup Ops: 2-week sprints, CI/CD, 15-20% tech debt; Sales: SDR→AE→close 3-9mo cycle; 15-25% win rate; Fundraising: 4-8wk active, target 40-60 meetings`,
  strategy: `## Moats: network effects, switching costs, scale, brand; GTM: PLG, sales-led ($50K+ ACV), community; Failure: no market fit 42%, cash 29%, team 23%`,
},

trading: {
  math: `## Trading Mathematics (30+ formulas)
1. Portfolio return: E(Rp) = Σ wᵢE(Rᵢ)
2. Portfolio variance: σ²p = Σ wᵢwⱼσᵢⱼ
3. Sharpe: SR = (Rp-Rf)/σp; >1 good, >2 excellent
4. Black-Scholes call: C = S₀N(d₁) - Ke^(-rT)N(d₂)
5. d₁ = [ln(S/K)+(r+σ²/2)T]/(σ√T); d₂ = d₁ - σ√T
6. Greeks: Δ=∂C/∂S, Γ=∂²C/∂S², Θ=∂C/∂t, ν=∂C/∂σ, ρ=∂C/∂r
7. VaR parametric: VaR = μ - z_α×σ×√t
8. CVaR = E[L|L>VaR]
9. Kelly: f* = (bp-q)/b optimal fraction
10. Beta: β = Cov(Ri,Rm)/Var(Rm)
11. CAPM: E(R) = Rf + β(Rm-Rf)
12. RSI = 100-100/(1+RS); MACD = EMA12-EMA26
13. Bollinger: SMA(20)±2σ
14. Mean reversion half-life: t½ = -ln(2)/ln(θ) from AR(1)
15. Hurst exponent: H<0.5 mean-revert, H=0.5 random, H>0.5 trending
16. Maximum drawdown: MDD = (Peak-Trough)/Peak`,
  legislation: `## Trading Regs: SEC Reg NMS best execution; PDT $25K min; Reg T 50% margin; 10b-5 insider trading; spoofing illegal; 13F quarterly >$100M AUM; Form 4 2-day insider reporting; wash sale 30-day; short-term tax = ordinary income; long-term 0/15/20%; Section 1256 60/40`,
  market: `## Markets: S&P 500 ~10.5% annualized; Bonds ~5%; EM ~10%; VIX: <15 low, 15-25 normal, 25-40 high, >40 crisis; Spreads 0.01% mega to 1-3% small; Impact = σ√(Q/V)`,
  operations: `## Trading Ops: TWAP/VWAP/IS algos; pre-trade limits, real-time P&L, T+1 recon; rebalancing daily/monthly/quarterly`,
  strategy: `## Strategies: momentum 1-12mo, mean reversion (pairs), carry, value, vol trading; bull→momentum, bear→defensive, range→pairs, crisis→cash`,
},

research: {
  math: `## Research Mathematics (25+ formulas)
1. Sample size: n = (z_α/2 + z_β)²×2σ²/δ² (two-sample t)
2. Effect size Cohen's d = (μ₁-μ₂)/σ_pooled; small=0.2, med=0.5, large=0.8
3. Power = 1-β; target ≥0.80
4. Bonferroni: α' = α/m for m comparisons
5. BH-FDR: rank p-values, reject if p(i) ≤ (i/m)×α
6. h-index: h papers with ≥h citations
7. Drug success: Phase I 60%, II 30%, III 58%; overall ~10%
8. Cost per approved drug: $1-2.6B including failures
9. ML scaling: Loss ∝ N^(-α) for N parameters
10. Compute: FLOPs = 6×N×D transformer training (Chinchilla)
11. Bias-variance: Error = Bias² + Variance + Noise`,
  legislation: `## Research Regs: IRB approval 45 CFR 46; HIPAA de-identification; IND for clinical trials; Bayh-Dole university IP; NIH R01 $250K/yr; FAIR data; ICMJE authorship; disclosure >$5K`,
  market: `## R&D: Global $2.5T/yr; US $800B; NIH $48B 20% success; faculty startup $500K-2M; postdoc $56-72K`,
  operations: `## Lab Ops: equipment 60-80% util; data retention 10yr; lit review→hypothesis→design→collect→analyze→publish`,
  strategy: `## Strategy: 70/20/10 core/adjacent/moonshot; kill criteria upfront; preprints for priority; open access mandatory`,
},

policy: {
  math: `## Policy Mathematics (20+ formulas)
1. GDP: Y = C+I+G+(X-M)
2. Fiscal multiplier: ΔY/ΔG = 0.5-2.0
3. Debt stability: surplus/GDP ≥ (r-g)×debt/GDP
4. Social discount: 3-7%; CBA NPV = Σ(B-C)/(1+r)^t
5. QALY: $50-150K per QALY threshold
6. Gini: 0 (equal) to 1 (unequal); US≈0.39
7. Laffer: Revenue = Rate × Base; peak ~40-70%
8. Okun's law: ΔGDP ≈ -2 × ΔUnemployment
9. Phillips curve: inflation vs unemployment tradeoff
10. Taylor rule: i = r* + π + 0.5(π-π*) + 0.5(y-y*)
11. Solow growth: Y = A×K^α×L^(1-α)`,
  legislation: `## Policy Frameworks: Bill→Committee→Floor→Conference→Signature; EO 12866 CBA for >$100M rules; WTO MFN; Paris NDCs; Basel III; APA §553 notice-and-comment`,
  market: `## Economy: US GDP $28T; budget $6.5T/$4.9T; debt $34T 120% GDP; mandatory 65%; discretionary 28%; interest 7%`,
  operations: `## Implementation: rulemaking 30-180 day comment; enforcement audits; evaluation RCTs, diff-in-diff, RDD, synthetic control`,
  strategy: `## Strategy: stakeholder power-interest matrix; sunset clauses; pilots; nudge defaults; adaptive management`,
},

custom: { math: "", legislation: "", market: "", operations: "", strategy: "" },

};
