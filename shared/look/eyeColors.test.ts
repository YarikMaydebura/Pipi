import { describe, expect, it } from 'vitest';
import { EyeState } from '../protocol';
import { EYE_TEAL, EYE_TINTS, eyePaletteFor, PALETTES } from './eyeColors';
import { computeEyeFrame, PET_EYE_LOOKS, type EyeLook } from './eyeFrame';

const HEX = /^#[0-9a-f]{6}$/;
const ALL_LOOKS: readonly EyeLook[] = [...EyeState.options, ...PET_EYE_LOOKS];

describe('eye tints (one place for both bodies)', () => {
  it.each(ALL_LOOKS)('has a full #rrggbb palette for %s', (look) => {
    const palette = eyePaletteFor(look);
    for (const colour of [palette.light, palette.mid, palette.deep]) expect(colour).toMatch(HEX);
  });

  it('keeps the identity teal for the resting face', () => {
    expect(eyePaletteFor('idle').mid).toBe(EYE_TEAL);
    expect(eyePaletteFor('blink')).toEqual(eyePaletteFor('idle'));
  });

  it('gives each meaningful state its own colour', () => {
    const tinted = ['idle', 'listening', 'thinking', 'happy', 'sad', 'countdown', 'signal_go'];
    const mids = tinted.map((state) => eyePaletteFor(state as EyeLook).mid);
    expect(new Set(mids).size).toBe(tinted.length);
  });

  it('uses the planned hues: cyan listening, violet thinking, warm happy, blue sad', () => {
    expect(EYE_TINTS.listening).toBe(PALETTES.cyan);
    expect(EYE_TINTS.thinking).toBe(PALETTES.violet);
    expect(EYE_TINTS.happy).toBe(PALETTES.warm);
    expect(EYE_TINTS.sad).toBe(PALETTES.blue);
    expect(EYE_TINTS.countdown).toBe(PALETTES.amber);
    expect(EYE_TINTS.signal_go).toBe(PALETTES.green);
    expect(EYE_TINTS.love).toBe(PALETTES.heartPink);
  });

  it.each(ALL_LOOKS)('is what computeEyeFrame paints for %s', (look) => {
    expect(computeEyeFrame(look, 0.3).palette).toBe(eyePaletteFor(look));
  });
});
