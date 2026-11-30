"""一键生成动画视频 (AI > 小视频 > 一键生成动画视频): a topic or a script -> a motion-graphics video drawn
entirely in code (HyperFrames: HTML + GSAP rendered frame by frame), narrated, cut on the music's beat, with
sound effects, as an editable AICut project.

    plan.py      the language model writes the narration and the storyboard (shot list, one motion idea per shot)
    shots.py     the shot types (blueprints) and what each needs
    styles.py    the visual styles (palette, type, background, motion personality)
    compose.py   timing (voice, beats, transitions, cues) and the HyperFrames document
    aishot.py    shots the model designs itself (on top of the engine's helpers), checked and repaired
    engine.js    the motion engine: backgrounds, transitions and every shot type
    pipeline.py  the tasks anim_plan and anim_video
"""
