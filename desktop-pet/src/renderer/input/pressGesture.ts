// Pure decision "was this press on Pipi a click or a drag?" (no DOM, unit-tested), plus a small
// throttle for the pet's own click feedback.
//
// - The drag starts only when the cursor has moved more than `dragStartPx` in WINDOW
//   coordinates (clientX/Y). Before the drag starts the window does not move, so these are
//   exact; screen coordinates are only used after that (the window then follows the cursor).
// - A press that did start a drag but was released quickly and almost in place (trackpad
//   jitter while clicking) still counts as a click, so a click is never lost.

export const PRESS = {
  dragStartPx: 6, // window px before a press becomes a drag
  clickSlopPx: 12, // screen px an accidental drag may travel and still be a click
  clickMaxMs: 300, // ... if it is released within this time
} as const;

export interface PressSample {
  readonly clientX: number;
  readonly clientY: number;
  readonly screenX: number;
  readonly screenY: number;
  /** Monotonic time in ms (event.timeStamp / performance.now()). */
  readonly timeMs: number;
}

export interface PressResult {
  /** 'click' = a poke on Pipi; 'drag-end' = Pipi was carried somewhere. */
  readonly kind: 'click' | 'drag-end';
  /** True when a drag was started (the caller must end it, also for a click). */
  readonly dragged: boolean;
}

export class PressTracker {
  private isDragging = false;
  private maxScreenTravel = 0;

  constructor(private readonly start: PressSample) {}

  get dragging(): boolean {
    return this.isDragging;
  }

  /** Track a move; true exactly once, when the drag starts. */
  move(sample: PressSample): boolean {
    this.maxScreenTravel = Math.max(this.maxScreenTravel, this.screenTravel(sample));
    if (this.isDragging) return false;
    const windowTravel = Math.hypot(
      sample.clientX - this.start.clientX,
      sample.clientY - this.start.clientY,
    );
    if (windowTravel <= PRESS.dragStartPx) return false;
    this.isDragging = true;
    return true;
  }

  release(sample: PressSample): PressResult {
    if (!this.isDragging) return { kind: 'click', dragged: false };
    const travel = Math.max(this.maxScreenTravel, this.screenTravel(sample));
    const quick = sample.timeMs - this.start.timeMs <= PRESS.clickMaxMs;
    const inPlace = travel <= PRESS.clickSlopPx;
    return { kind: quick && inPlace ? 'click' : 'drag-end', dragged: true };
  }

  private screenTravel(sample: PressSample): number {
    return Math.hypot(sample.screenX - this.start.screenX, sample.screenY - this.start.screenY);
  }
}

/** At most one accepted call per `minGapMs`; blocked calls do not move the window. */
export class Throttle {
  private last = Number.NEGATIVE_INFINITY;

  constructor(private readonly minGapMs: number) {}

  tryAcquire(nowMs: number): boolean {
    if (nowMs - this.last < this.minGapMs) return false;
    this.last = nowMs;
    return true;
  }
}
