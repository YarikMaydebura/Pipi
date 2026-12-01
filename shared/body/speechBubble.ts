// The speech bubble above Pipi's head (subtitles). Text is set with textContent only, never as
// HTML. Looks and the pop-in animation live in style.css (.speech-bubble).
//
// The bubble hangs from the top of the small pet window and grows downwards, so a long line
// would slide over Pipi's face. `data-size` lets the CSS shrink long lines (smaller text, at
// most 4 lines). Replies are also sent one sentence at a time, which keeps most bubbles short.

export interface CaptionView {
  show(text: string): void;
  hide(): void;
}

export type BubbleSize = 'short' | 'medium' | 'long';

/** Up to this many characters: normal text. */
export const BUBBLE_SHORT_CHARS = 60;
/** More than this: the smallest text. */
export const BUBBLE_LONG_CHARS = 110;

export function bubbleSize(text: string): BubbleSize {
  if (text.length <= BUBBLE_SHORT_CHARS) return 'short';
  return text.length <= BUBBLE_LONG_CHARS ? 'medium' : 'long';
}

export function createSpeechBubble(root: HTMLElement): CaptionView {
  const text = root.querySelector<HTMLElement>('.speech-bubble-text') ?? root;
  return {
    show(value) {
      text.textContent = value;
      root.dataset['size'] = bubbleSize(value);
      root.dataset['visible'] = 'true';
      root.setAttribute('aria-hidden', 'false');
    },
    hide() {
      root.dataset['visible'] = 'false';
      root.setAttribute('aria-hidden', 'true');
    },
  };
}
