import type { Phoneme } from '@hikari/protocol';

/**
 * Mouth shapes for typed text. In the app the voice engine sends real phoneme timings; a browser voice sends none, so
 * this reads letters as sounds (close enough for Hindi and Hinglish, rough for English) and spreads them over the
 * expected length of the line. The player corrects the timing at every word the browser reports.
 */
const DIGRAPHS: Record<string, string> = {
  aa: 'aː', ee: 'iː', ea: 'iː', ii: 'iː', oo: 'uː', uu: 'uː', ou: 'ʊ', ow: 'oː', ai: 'ɛː', ay: 'eː', ei: 'eː', au: 'ɔː',
  sh: 'ʃ', ch: 'tʃ', th: 't̪', ph: 'f', bh: 'bʱ', ng: 'ŋ', ck: 'k', wh: 'w',
};
const LETTERS: Record<string, string> = {
  a: 'a', e: 'e', i: 'ɪ', o: 'o', u: 'ʊ', y: 'j', b: 'b', c: 'k', d: 'd', f: 'f', g: 'ɡ', h: 'h', j: 'dʒ', k: 'k', l: 'l',
  m: 'm', n: 'n', p: 'p', q: 'k', r: 'r', s: 's', t: 't', v: 'v', w: 'w', x: 's', z: 'z',
  अ: 'ə', आ: 'aː', इ: 'ɪ', ई: 'iː', उ: 'ʊ', ऊ: 'uː', ए: 'eː', ऐ: 'ɛː', ओ: 'oː', औ: 'ɔː', ऋ: 'r',
  'ा': 'aː', 'ि': 'ɪ', 'ी': 'iː', 'ु': 'ʊ', 'ू': 'uː', 'े': 'eː', 'ै': 'ɛː', 'ो': 'oː', 'ौ': 'ɔː', 'ृ': 'r',
  क: 'k', ख: 'k', ग: 'ɡ', घ: 'ɡ', ङ: 'ŋ', च: 'tʃ', छ: 'tʃ', ज: 'dʒ', झ: 'dʒ', ञ: 'n', ट: 't', ठ: 't', ड: 'd', ढ: 'd', ण: 'n',
  त: 't̪', थ: 't̪', द: 'd̪', ध: 'd̪', न: 'n', प: 'p', फ: 'f', ब: 'b', भ: 'bʱ', म: 'm', य: 'j', र: 'r', ल: 'l', व: 'ʋ',
  श: 'ʃ', ष: 'ʃ', स: 's', ह: 'h', 'ं': 'n', 'ँ': 'n',
};
const DEVANAGARI_CONSONANT = /[क-ह]/;
/** Signs that replace or remove the "a" a Devanagari consonant carries. */
const VOWEL_SIGN = /[\u093e-\u094d]/;
const VOWEL = /^[aeiouəɛɔɪʊ]/;

/** Sounds of `text` with times in ms. Punctuation closes the mouth for a moment. */
export function textToPhonemes(text: string): Phoneme[] {
  const chars = [...text.toLowerCase().normalize('NFC')];
  const out: Phoneme[] = [];
  let t = 0;
  const push = (p: string, ms: number) => {
    out.push({ p, start: t, end: t + ms });
    t += ms;
  };
  for (let i = 0; i < chars.length; i++) {
    const c = chars[i];
    const pair = DIGRAPHS[c + (chars[i + 1] ?? '')];
    const p = pair ?? LETTERS[c];
    if (pair) i++;
    if (p) push(p, VOWEL.test(p) ? (p.includes('ː') ? 130 : 95) : 60);
    else if (/[.!?।…]/.test(c)) push('sil', 280);
    else if (/[,;:—]/.test(c)) push('sil', 160);
    else if (/\s/.test(c)) push('sil', 30);
    else if (/\d/.test(c)) push('e', 260);
    if (DEVANAGARI_CONSONANT.test(c)) {
      const next = chars[i + 1] ?? ' ';
      // The inherent vowel, which Hindi drops at the end of a word.
      if (!VOWEL_SIGN.test(next) && /[\u0900-\u097f]/.test(next)) push('ə', 70);
    }
  }
  return out;
}

export const durationMs = (phonemes: readonly Phoneme[]) => phonemes.at(-1)?.end ?? 0;

/**
 * A voice that runs on this device, or none. Browsers also offer voices that send the text to a server
 * (`localService: false`); the playground promises that what you type stays here, so those are never used.
 */
export function localVoice(voices: readonly SpeechSynthesisVoice[], text: string): SpeechSynthesisVoice | undefined {
  const local = voices.filter((v) => v.localService);
  const tags = /[\u0900-\u097f]/.test(text) ? ['hi'] : ['en-in', 'en-us', 'en'];
  for (const tag of tags) {
    const matches = local.filter((v) => v.lang.toLowerCase().replace('_', '-').startsWith(tag));
    if (matches.length) return matches.find((v) => v.default) ?? matches[0];
  }
  return undefined;
}

let listReady: Promise<void> | undefined;

/**
 * This browser's voices. Some browsers fill the list only after the first request (about two seconds on a cold start),
 * so the first call, made while the character loads, starts one wait of at most five seconds that later calls share.
 */
export async function loadVoices(): Promise<SpeechSynthesisVoice[]> {
  const synth = window.speechSynthesis as SpeechSynthesis | undefined;
  if (!synth) return [];
  if (!synth.getVoices().length) {
    listReady ??= new Promise((done) => {
      synth.addEventListener('voiceschanged', () => done(), { once: true });
      setTimeout(done, 5000);
    });
    await listReady;
  }
  return synth.getVoices();
}
