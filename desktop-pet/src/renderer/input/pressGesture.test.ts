import { describe, expect, it } from 'vitest';
import { PRESS, PressTracker, Throttle, type PressSample } from './pressGesture';

/** A sample at window point (x, y); the window sits at screen (1000, 500) unless moved. */
const at = (x: number, y: number, timeMs: number, windowX = 1000, windowY = 500): PressSample => ({
  clientX: x,
  clientY: y,
  screenX: windowX + x,
  screenY: windowY + y,
  timeMs,
});

describe('PressTracker: click or drag', () => {
  it('treats a press without movement as a click', () => {
    const press = new PressTracker(at(160, 300, 0));
    expect(press.release(at(160, 300, 90))).toEqual({ kind: 'click', dragged: false });
  });

  it('ignores small jitter below the drag threshold', () => {
    const press = new PressTracker(at(160, 300, 0));
    expect(press.move(at(160 + PRESS.dragStartPx - 1, 300, 30))).toBe(false);
    expect(press.dragging).toBe(false);
    expect(press.release(at(161, 301, 120)).kind).toBe('click');
  });

  it('starts a drag once, when the cursor moves past the threshold', () => {
    const press = new PressTracker(at(160, 300, 0));
    expect(press.move(at(160 + PRESS.dragStartPx + 1, 300, 30))).toBe(true);
    expect(press.dragging).toBe(true);
    expect(press.move(at(200, 300, 60))).toBe(false); // already dragging
  });

  it('ends a real drag as a drag, not a click', () => {
    const press = new PressTracker(at(160, 300, 0));
    press.move(at(180, 300, 50));
    // The window follows the cursor: clientX stays, screenX moves.
    expect(press.release(at(160, 300, 900, 1120, 500))).toEqual({
      kind: 'drag-end',
      dragged: true,
    });
  });

  it('still counts a short, tiny accidental drag (trackpad jitter) as a click', () => {
    const press = new PressTracker(at(160, 300, 0));
    expect(press.move(at(160 + PRESS.dragStartPx + 1, 300, 40))).toBe(true);
    expect(press.release(at(160, 300, PRESS.clickMaxMs - 10, 1000 + 8, 500))).toEqual({
      kind: 'click',
      dragged: true,
    });
  });

  it('does not count a fast flick across the screen as a click', () => {
    const press = new PressTracker(at(160, 300, 0));
    press.move(at(180, 300, 40));
    expect(press.release(at(160, 300, 150, 1200, 500)).kind).toBe('drag-end');
  });

  it('decides the drag start on window coordinates, so odd screen coordinates cannot fake one', () => {
    const press = new PressTracker(at(160, 300, 0));
    // Same window point, but the screen coordinates jump (e.g. another display convention).
    expect(press.move({ ...at(160, 300, 30), screenY: 2000 })).toBe(false);
    expect(press.release(at(160, 300, 100)).kind).toBe('click');
  });
});

describe('Throttle', () => {
  it('lets the first call through and blocks calls inside the gap', () => {
    const throttle = new Throttle(200);
    expect(throttle.tryAcquire(1000)).toBe(true);
    expect(throttle.tryAcquire(1100)).toBe(false);
    expect(throttle.tryAcquire(1199)).toBe(false);
    expect(throttle.tryAcquire(1200)).toBe(true);
  });

  it('does not extend the gap with blocked calls (spam still gets regular reactions)', () => {
    const throttle = new Throttle(200);
    const accepted = [];
    for (let t = 0; t <= 1000; t += 50) if (throttle.tryAcquire(t)) accepted.push(t);
    expect(accepted).toEqual([0, 200, 400, 600, 800, 1000]);
  });
});
