// Pipi's eye colours: ONE place for every body that draws the eyes (desktop pet 3D + 2D
// fallback, fake robot). Keeping them here keeps both bodies' eyes identical — the "same
// eyes" continuity cue of the study. The resting face keeps the identity teal; other states
// get a subtle tint so the participant can read what Pipi is doing from the colour alone.
import type { EyeLook } from './eyeFrame';

/** Colours of the glowing eye, from top (light) to bottom (deep). */
export interface EyePalette {
  readonly light: string;
  readonly mid: string;
  readonly deep: string;
}

/** Pipi's identity colour (docs/SYSTEM_DESIGN.md §5 "Look"). */
export const EYE_TEAL = '#3fe0c5';

export const PALETTES = {
  teal: { light: '#b8fff1', mid: EYE_TEAL, deep: '#17a58f' },
  brightTeal: { light: '#e4fffa', mid: '#52f2d8', deep: '#10a891' },
  cyan: { light: '#d4f8ff', mid: '#48d6f2', deep: '#168fb8' }, // listening: soft cyan
  violet: { light: '#eee3ff', mid: '#a98cff', deep: '#6c50d8' }, // thinking
  warm: { light: '#fff3d1', mid: '#ffd36b', deep: '#e0902f' }, // happy: sunny gold
  blue: { light: '#d8e6ff', mid: '#6f9cff', deep: '#3b5dc6' }, // sad
  dusk: { light: '#e0e5f6', mid: '#93a5d8', deep: '#5a68a0' }, // sleepy: dimmed lavender
  amber: { light: '#fff1c4', mid: '#ffb22e', deep: '#d4600a' }, // countdown
  green: { light: '#e6ffe9', mid: '#45f27f', deep: '#0d9a3f' }, // signal_go
  heartPink: { light: '#ffd3dc', mid: '#ff7a93', deep: '#e2456a' }, // love (pet only)
} as const satisfies Record<string, EyePalette>;

// Record<EyeLook, ...> makes the compiler fail if a state is ever missing here.
export const EYE_TINTS: Readonly<Record<EyeLook, EyePalette>> = {
  idle: PALETTES.teal,
  blink: PALETTES.teal,
  listening: PALETTES.cyan,
  thinking: PALETTES.violet,
  happy: PALETTES.warm,
  sad: PALETTES.blue,
  surprised: PALETTES.brightTeal,
  determined: PALETTES.brightTeal,
  sleepy: PALETTES.dusk,
  off: PALETTES.teal, // nothing is drawn
  countdown: PALETTES.amber,
  signal_go: PALETTES.green,
  love: PALETTES.heartPink,
};

/** The palette the eyes glow in for `look`. */
export function eyePaletteFor(look: EyeLook): EyePalette {
  return EYE_TINTS[look];
}
