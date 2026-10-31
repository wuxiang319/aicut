"""Muse (muse.ai, Meta) video generation: 10-second clips with sound, driven through the web page.

    web.py          browser automation (vendored from the muse-video-orchestrator skill)
    run.py          async wrapper: profile lock, progress, cancel, login, aspect-ratio refs
    plan.py         prompts: polish one idea, story / ad storyboard, short-video visuals
    subs.py         subtitles from the script text, timed with local Whisper
    voice.py        optional voice unify (Demucs + Seed-VC in the separate voicevc env)
    pipeline.py     the sidecar tasks (muse_clip, muse_story_*, muse_login, muse_check)
"""
