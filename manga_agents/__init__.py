# manga_agents — Pyxel Oracle Manga/Manhwa generation pipeline
#
# New architecture (v2):
#   world_state       — single source of truth for all character / env state
#   scene_decomposer  — typed NarrativeBeats with emotion extraction
#   fight_choreographer — multi-panel fight sequence choreography
#   panel_geometry    — 40+ diverse page layouts driven by scene energy
#   prompt_builder    — WorldState-aware prompt assembly (v2)
#   continuity_checker — full-coverage visual consistency validation (v2)
#   manga_pipeline    — high-level orchestrator wiring all components
#
# Legacy modules (still active, backward-compatible):
#   manga_planner, character_bible, panel_director, page_compositor, bubble_engine
#   manga_router — API layer (uses legacy + new pipeline)
