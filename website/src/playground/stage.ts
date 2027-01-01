// The desktop app's own renderer, animator and lip sync, so the playground moves exactly like the app.
import { IkiAvatar } from '../../../apps/desktop/src/avatar/iki/IkiAvatar';
import type { CharacterJson } from '../../../apps/desktop/src/avatar/characters';
import { LipSyncEngine } from '../../../apps/desktop/src/lipsync/engine';
import type { Emotion } from '@hikari/protocol';
import { durationMs, loadVoices, localVoice, textToPhonemes } from './speech';

const packs = import.meta.glob<CharacterJson>('../../../characters/{makima,reze,rize,cheng-xiaoshi,lu-guang}/character.json', { eager: true, import: 'default' });
const rigs = import.meta.glob<string>('../../../characters/{makima,reze,rize,cheng-xiaoshi,lu-guang}/model/*.iki', { eager: true, query: '?url', import: 'default' });

const clamp = (v: number) => Math.max(-1, Math.min(1, v));
/** A browser that never starts the voice (no audio device, blocked) still gets the lips. */
const VOICE_START_MS = 1500;

export class PlaygroundStage {
  private lips = new LipSyncEngine();
  private raf = 0;
  private last = 0;
  private visible = true;
  private speech = 0;
  private timers = new Set<number>();
  private cleanup: (() => void)[] = [];

  private constructor(host: HTMLElement, private avatar: IkiAvatar, readonly moves: string[]) {
    const ro = new ResizeObserver(() => avatar.resize());
    ro.observe(host);
    const io = new IntersectionObserver(([e]) => {
      this.visible = e.isIntersecting;
      this.wake();
    });
    io.observe(host);
    const onVisibility = () => this.wake();
    const onPointer = (e: PointerEvent) => {
      const r = host.getBoundingClientRect();
      avatar.lookAt(clamp(((e.clientX - r.left) / r.width - 0.5) * 2), clamp((0.25 - (e.clientY - r.top) / r.height) * 2));
    };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('pointermove', onPointer, { passive: true });
    this.cleanup.push(
      () => ro.disconnect(),
      () => io.disconnect(),
      () => document.removeEventListener('visibilitychange', onVisibility),
      () => window.removeEventListener('pointermove', onPointer),
    );
    this.wake();
  }

  static async create(host: HTMLElement, id: string): Promise<PlaygroundStage> {
    const json = Object.entries(packs).find(([path]) => path.includes(`/${id}/`))?.[1];
    const modelUrl = Object.entries(rigs).find(([path]) => path.includes(`/${id}/`))?.[1];
    if (!json || !modelUrl) throw new Error(`no rig for ${id}`);
    void loadVoices(); // ready by the first line
    const avatar = await IkiAvatar.create(host, { ...json, source: 'builtin', modelUrl, personaText: '' });
    return new PlaygroundStage(host, avatar, [...(json.signatureMotions ?? []), 'wave', 'nod', 'laugh']);
  }

  /** Draws only while she is on screen in a visible tab. */
  private wake(): void {
    cancelAnimationFrame(this.raf);
    if (!this.visible || document.hidden) return;
    this.last = performance.now();
    const frame = (now: number) => {
      this.raf = requestAnimationFrame(frame);
      const dt = Math.min(0.1, (now - this.last) / 1000);
      this.last = now;
      this.avatar.setVisemes(this.lips.sample(now / 1000, dt));
      this.avatar.update(dt);
    };
    this.raf = requestAnimationFrame(frame);
  }

  play(move: string): void {
    this.avatar.playMotion(move, { interrupt: true });
  }

  feel(emotion: Emotion): void {
    this.avatar.setExpression(emotion, emotion === 'neutral' ? 0 : 1);
  }

  private after(ms: number, run: () => void): void {
    const id = window.setTimeout(() => {
      this.timers.delete(id);
      run();
    }, ms);
    this.timers.add(id);
  }

  /** Move her lips through `text` from character `from` on, starting now. Returns how long that takes. */
  private mouth(text: string, from = 0): number {
    const phonemes = textToPhonemes(text.slice(from));
    this.lips.clear();
    this.lips.addChunk(performance.now() / 1000, phonemes, /[\u0900-\u097f]/.test(text) ? 'hi' : 'hinglish');
    return durationMs(phonemes);
  }

  /**
   * Say a line with a voice on this device. `onSilent` runs if there is no usable one and only the lips move;
   * `onEnd` runs once at the end, unless interrupted.
   */
  async say(text: string, onEnd: () => void, onSilent: () => void): Promise<void> {
    this.hush();
    const run = ++this.speech;
    const live = () => run === this.speech;
    const voices = await loadVoices();
    if (!live()) return;
    const finish = () => {
      if (!live()) return;
      this.hush();
      onEnd();
    };
    const silent = () => {
      onSilent();
      this.after(this.mouth(text) + 200, finish);
    };
    this.avatar.setState('speaking');

    const synth = window.speechSynthesis as SpeechSynthesis | undefined;
    const voice = localVoice(voices, text);
    if (!synth || !voice) {
      silent();
      return;
    }
    const line = new SpeechSynthesisUtterance(text);
    line.voice = voice;
    line.lang = voice.lang;
    let started = false;
    line.onstart = () => {
      if (!live() || started) return;
      started = true;
      this.mouth(text);
    };
    line.onboundary = (e) => {
      if (live() && started && e.name !== 'sentence') this.mouth(text, e.charIndex);
    };
    // Some browsers end or refuse a line they never started: then only the lips move.
    line.onend = line.onerror = () => {
      if (!live()) return;
      if (started) return finish();
      started = true;
      silent();
    };
    synth.speak(line);
    this.after(VOICE_START_MS, () => {
      if (!live() || started) return;
      started = true;
      line.onend = line.onerror = null; // cancel() reports to both
      synth.cancel();
      silent();
    });
  }

  /** Stop talking at once. */
  hush(): void {
    this.speech++;
    this.timers.forEach((id) => clearTimeout(id));
    this.timers.clear();
    const synth = window.speechSynthesis as SpeechSynthesis | undefined;
    if (synth?.speaking || synth?.pending) synth.cancel();
    this.lips.clear();
    this.avatar.setState('idle');
  }

  destroy(): void {
    this.hush();
    cancelAnimationFrame(this.raf);
    this.cleanup.forEach((stop) => stop());
    this.avatar.destroy();
  }
}
