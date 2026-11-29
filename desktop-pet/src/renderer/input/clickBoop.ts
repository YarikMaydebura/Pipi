// Instant feedback for a click on Pipi: a short squash-and-stretch "boop" of the whole drawing
// (CSS transform via the Web Animations API, so it stays on the compositor and never touches
// the 3D clips). It plays on top of anything — also while Pipi talks or the brain plays a
// motion — because it does not replace any animation. Throttled, so spam-clicking just gives
// a steady rhythm of boops. The caller skips it while Pipi jumps or is off screen.
import { Throttle } from './pressGesture';

export const BOOP = {
  durationMs: 280,
  minGapMs: 180,
  squash: 0.07, // how much flatter / wider at the bottom of the boop
  reducedSquash: 0.025,
} as const;

/** Keyframes of one boop (pure). The transform origin is Pipi's feet (style.css). */
export function boopKeyframes(squash: number): Keyframe[] {
  const s = (x: number, y: number): string => `scale(${x.toFixed(3)}, ${y.toFixed(3)})`;
  return [
    { transform: s(1, 1) },
    { transform: s(1 + squash, 1 - squash), offset: 0.3 },
    { transform: s(1 - squash * 0.4, 1 + squash * 0.5), offset: 0.65 },
    { transform: s(1, 1) },
  ];
}

export interface ClickBoopOptions {
  /** The element that shows Pipi right now (3D canvas or 2D fallback), or null. */
  readonly target: () => HTMLElement | null;
  readonly reducedMotion: () => boolean;
  readonly now?: () => number;
}

/** Returns `boop()`: plays one boop unless the last one was less than BOOP.minGapMs ago. */
export function createClickBoop(options: ClickBoopOptions): () => boolean {
  const throttle = new Throttle(BOOP.minGapMs);
  const now = options.now ?? (() => performance.now());
  let running: Animation | null = null;
  return () => {
    const element = options.target();
    if (!element || !throttle.tryAcquire(now())) return false;
    running?.cancel();
    const squash = options.reducedMotion() ? BOOP.reducedSquash : BOOP.squash;
    try {
      running = element.animate(boopKeyframes(squash), {
        duration: BOOP.durationMs,
        easing: 'ease-out',
      });
    } catch (error: unknown) {
      console.warn('[pipi] click boop failed:', error); // cosmetic only: never break a click
      return false;
    }
    return true;
  };
}
