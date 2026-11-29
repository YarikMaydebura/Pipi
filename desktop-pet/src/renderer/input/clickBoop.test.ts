import { describe, expect, it, vi } from 'vitest';
import { BOOP, boopKeyframes, createClickBoop } from './clickBoop';

/** A stand-in element that records animate() calls (vitest runs without a DOM). */
function fakeElement() {
  const animations: { cancel: ReturnType<typeof vi.fn> }[] = [];
  const animate = vi.fn(() => {
    const animation = { cancel: vi.fn() };
    animations.push(animation);
    return animation;
  });
  return { element: { animate } as unknown as HTMLElement, animate, animations };
}

describe('boopKeyframes', () => {
  it('starts and ends at rest and only uses transforms', () => {
    const frames = boopKeyframes(0.07);
    expect(frames[0]).toEqual({ transform: 'scale(1.000, 1.000)' });
    expect(frames.at(-1)).toEqual({ transform: 'scale(1.000, 1.000)' });
    for (const frame of frames) {
      expect(Object.keys(frame).filter((k) => k !== 'offset')).toEqual(['transform']);
    }
    expect(frames[1]?.transform).toBe('scale(1.070, 0.930)'); // squashed: wider, flatter
  });
});

describe('createClickBoop', () => {
  it('plays at most one boop per minimum gap (spam-click safe)', () => {
    let t = 0;
    const { element, animate } = fakeElement();
    const boop = createClickBoop({
      target: () => element,
      reducedMotion: () => false,
      now: () => t,
    });
    expect(boop()).toBe(true);
    t = BOOP.minGapMs - 1;
    expect(boop()).toBe(false);
    t = BOOP.minGapMs;
    expect(boop()).toBe(true);
    expect(animate).toHaveBeenCalledTimes(2);
  });

  it('uses a smaller squash with reduced motion and cancels the previous boop', () => {
    let t = 0;
    const { element, animate, animations } = fakeElement();
    const boop = createClickBoop({
      target: () => element,
      reducedMotion: () => true,
      now: () => t,
    });
    boop();
    t = 1000;
    boop();
    expect(animate).toHaveBeenLastCalledWith(boopKeyframes(BOOP.reducedSquash), expect.anything());
    expect(animations[0]?.cancel).toHaveBeenCalled();
  });

  it('does nothing without a target and survives a failing animate()', () => {
    expect(createClickBoop({ target: () => null, reducedMotion: () => false })()).toBe(false);
    const broken = {
      animate: () => {
        throw new Error('no WAAPI');
      },
    } as unknown as HTMLElement;
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    expect(
      createClickBoop({ target: () => broken, reducedMotion: () => false, now: () => 0 })(),
    ).toBe(false);
    warn.mockRestore();
  });
});
