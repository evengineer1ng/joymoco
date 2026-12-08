from __future__ import annotations
import copy
import json
import math
from pathlib import Path

LIBRARY_PATH = Path(__file__).resolve().parents[2] / 'profiles' / 'rumble-library.json'
SIDES = ('left', 'right', 'both', 'primary', 'left_leg', 'right_leg', 'controller')

def pulse(name, level, duration, count=1, gap=0, category='Clicks'):
    return dict(id=name, intensity=level, duration_ms=duration, pulses=count, gap_ms=gap, side='both', category=category)

def shaped(name, levels, duration, gap=0, category='Textures'):
    return dict(id=name, side='both', category=category, steps=[dict(intensity=x, duration_ms=duration, gap_ms=gap if i < len(levels)-1 else 0) for i,x in enumerate(levels)])

EXTRA_PRESETS = (
    pulse('whisper-tick', .08, 15), pulse('feather-touch', .12, 30),
    pulse('dry-click', .4, 18), pulse('crisp-click', .55, 25), pulse('button-detent', .32, 55),
    pulse('soft-double-click', .2, 25, 2, 65), pulse('tiny-triple', .16, 20, 3, 45),
    pulse('menu-step', .22, 20), pulse('selection-lock', .48, 60),
    pulse('deep-thud', .85, 150, category='Impacts'), pulse('light-knock', .42, 65, category='Impacts'),
    shaped('impact-decay', [.9,.6,.35,.15,.05], 30, category='Impacts'),
    shaped('soft-landing', [.15,.4,.3,.18,.06], 35, category='Impacts'),
    pulse('alert-double', .65, 90, 2, 100, 'Alerts'), pulse('urgent-triple', .8, 65, 3, 60, 'Alerts'),
    pulse('gentle-reminder', .25, 100, 2, 180, 'Alerts'),
    shaped('success-chime', [.2,.35,.55,.75], 40, 35, 'Feedback'),
    shaped('error-fall', [.7,.45,.2], 75, 55, 'Feedback'),
    shaped('level-up', [.15,.25,.4,.6,.85], 45, 20, 'Feedback'),
    shaped('power-up', [.08,.15,.24,.35,.48,.62,.78,.95], 60),
    shaped('power-down', [.85,.7,.55,.4,.28,.16,.08], 55),
    shaped('soft-swell', [.06,.12,.22,.35,.48,.35,.22,.12,.06], 65),
    shaped('breathing', [.08,.14,.24,.38,.5,.38,.24,.14,.08], 140),
    shaped('purring', [.18,.25,.18,.25,.18,.25,.18,.25], 65),
    pulse('fine-texture', .18, 15, 8, 20, 'Textures'),
    pulse('gravel', .42, 30, 6, 25, 'Textures'),
    shaped('rolling-rattle', [.2,.5,.25,.6,.3,.45,.15], 25, 15),
    shaped('heartbeat-soft', [.28,.12,.42], 65, 50, 'Rhythms'),
    pulse('slow-metronome', .3, 40, 4, 360, 'Rhythms'),
    pulse('fast-metronome', .3, 25, 6, 120, 'Rhythms'),
)

def effect_steps(effect):
    if effect.get('steps'):
        return [dict(step, side=step.get('side', effect.get('side', 'both'))) for step in effect['steps']]
    count = int(effect.get('pulses', 1))
    if not 1 <= count <= 32: raise ValueError('Use 1 to 32 pulses.')
    return [dict(intensity=effect.get('intensity', .4), duration_ms=effect.get('duration_ms', 45),
                 gap_ms=effect.get('gap_ms', 0) if i < count-1 else 0, side=effect.get('side', 'both')) for i in range(count)]

def validate_effect(effect):
    if not str(effect.get('id', '')).strip(): raise ValueError('Give your effect a name.')
    if not effect.get('steps') and not 0 <= int(effect.get('gap_ms', 0)) <= 2000: raise ValueError('Gap must be 0 to 2000 ms.')
    steps = effect_steps(effect)
    if not 1 <= len(steps) <= 32: raise ValueError('Use 1 to 32 pulses.')
    for step in steps:
        level = float(step['intensity'])
        if not math.isfinite(level) or not 0 <= level <= 1: raise ValueError('Intensity must be between 0 and 1.')
        if not 10 <= int(step['duration_ms']) <= 2000: raise ValueError('Pulse duration must be 10 to 2000 ms.')
        if not 0 <= int(step.get('gap_ms', 0)) <= 2000: raise ValueError('Gap must be 0 to 2000 ms.')
        if not all(x.strip() in SIDES for x in str(step['side']).split('+')): raise ValueError('Choose a valid controller route.')
    if sum(int(s['duration_ms']) + int(s.get('gap_ms', 0)) for s in steps) > 15000: raise ValueError('Keep effects within 15 seconds.')
    return effect

def timeline(effect):
    t = 0
    result = []
    for step in effect_steps(effect):
        end = t + int(step['duration_ms'])
        result.append((t, end, float(step['intensity']), step['side']))
        t = end + int(step.get('gap_ms', 0))
    return result, max(1, t)

def load_library(path=None):
    path = Path(path or LIBRARY_PATH)
    if not path.exists(): return []
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, list): raise ValueError('Rumble library must contain a list of effects.')
    for item in data: validate_effect(item)
    return data

def save_library_effect(effect, path=None):
    validate_effect(effect)
    path = Path(path or LIBRARY_PATH)
    data = load_library(path)
    data = [e for e in data if e['id'] != effect['id']] + [copy.deepcopy(effect)]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)

def seed_effects(profile, defaults):
    effects = profile.setdefault('rumble_effects', [])
    existing = {e['id'] for e in effects}
    # Profile definitions remain authoritative for existing assignments.
    for effect in [*load_library(), *defaults]:
        if effect['id'] not in existing:
            effects.append(copy.deepcopy(effect)); existing.add(effect['id'])
