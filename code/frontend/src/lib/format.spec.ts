import { describe, expect, it } from 'vitest';
import { fileSize } from './format';

describe('fileSize', () => {
  it.each([
    [12, '1 kB'],
    [2048, '2 kB'],
    [2_500_000, '2.5 MB'],
  ])('formats %i bytes', (bytes, text) => {
    expect(fileSize(bytes)).toBe(text);
  });
});
