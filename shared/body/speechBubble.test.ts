import { describe, expect, it } from 'vitest';
import {
  BUBBLE_LONG_CHARS,
  BUBBLE_SHORT_CHARS,
  bubbleSize,
  createSpeechBubble,
} from './speechBubble';

/** Just enough of an HTMLElement for the bubble (the tests run without a browser DOM). */
function fakeBubble(): { root: HTMLElement; text: { textContent: string } } {
  const text = { textContent: '' };
  const attributes: Record<string, string> = {};
  const root = {
    dataset: {} as DOMStringMap,
    querySelector: () => text,
    setAttribute: (name: string, value: string) => {
      attributes[name] = value;
    },
  } as unknown as HTMLElement;
  return { root, text };
}

describe('speech bubble size', () => {
  it('sorts lines into short, medium and long by their length', () => {
    expect(bubbleSize('Ta-da!')).toBe('short');
    expect(bubbleSize('x'.repeat(BUBBLE_SHORT_CHARS))).toBe('short');
    expect(bubbleSize('x'.repeat(BUBBLE_SHORT_CHARS + 1))).toBe('medium');
    expect(bubbleSize('x'.repeat(BUBBLE_LONG_CHARS + 1))).toBe('long');
  });

  it('marks the bubble with its size so long text gets smaller and never covers the face', () => {
    const { root, text } = fakeBubble();
    const bubble = createSpeechBubble(root);

    bubble.show(
      'In computing, word size is how many bits a processor handles at once, like 32-bit or ' +
        '64-bit. It affects memory addressability and performance of data operations.',
    );
    expect(root.dataset['size']).toBe('long');
    expect(root.dataset['visible']).toBe('true');

    bubble.show('Hi!');
    expect(root.dataset['size']).toBe('short');
    expect(text.textContent).toBe('Hi!'); // text only, never HTML
  });
});
