import { useEffect, useRef, useState } from 'react';
import { Loader2, Play, Square } from 'lucide-react';
import type { Emotion } from '@hikari/protocol';
import type { PlaygroundStage } from '../playground/stage';
import { CAST_CHARACTERS } from '../data/hikariData';

const MOODS: { id: Emotion; label: string }[] = [
  { id: 'neutral', label: 'Calm' },
  { id: 'joy', label: 'Happy' },
  { id: 'surprised', label: 'Surprised' },
  { id: 'shy', label: 'Shy' },
  { id: 'sorrow', label: 'Sad' },
  { id: 'angry', label: 'Angry' },
];
/** Download size of each rig, so nobody on a phone plan is surprised. */
const RIG_MB: Record<string, string> = { makima: '4.2', reze: '3.6', rize: '6.0', 'cheng-xiaoshi': '3.9', 'lu-guang': '3.3' };
const MAX_LINE = 160;

const moveLabel = (move: string) =>
  move === 'signature-wave-shy' ? 'Shy wave' : move.replace('signature-', '').replaceAll('-', ' ').replace(/^./, (c) => c.toUpperCase());

/** Try a character in the page. Nothing heavy loads before the visitor asks for it. */
export function Playground() {
  const host = useRef<HTMLDivElement>(null);
  const stage = useRef<PlaygroundStage | null>(null);
  const [id, setId] = useState('reze');
  const [started, setStarted] = useState(false);
  const [status, setStatus] = useState<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  const [attempt, setAttempt] = useState(0);
  const [moves, setMoves] = useState<string[]>([]);
  const [line, setLine] = useState('');
  const [talking, setTalking] = useState(false);
  const [voiceless, setVoiceless] = useState(false);
  const character = CAST_CHARACTERS.find((c) => c.id === id)!;
  const text = line.trim() || character.samples.hinglish;

  useEffect(() => {
    const el = host.current;
    if (!started || !el) return;
    let gone = false;
    setStatus('loading');
    import('../playground/stage')
      .then(({ PlaygroundStage }) => PlaygroundStage.create(el, id))
      .then((s) => {
        if (gone) return s.destroy();
        stage.current = s;
        setMoves(s.moves);
        setStatus('ready');
        s.play('wave');
      })
      .catch((e: unknown) => {
        console.error('playground', e);
        if (!gone) setStatus('failed');
      });
    return () => {
      gone = true;
      stage.current?.destroy();
      stage.current = null;
      setTalking(false);
    };
  }, [id, started, attempt]);

  const talk = (e: React.FormEvent) => {
    e.preventDefault();
    const s = stage.current;
    if (!s) return;
    if (talking) {
      s.hush();
      setTalking(false);
      return;
    }
    setTalking(true);
    setVoiceless(false);
    void s.say(text, () => setTalking(false), () => setVoiceless(true));
  };

  const ready = status === 'ready';
  return (
    <section id="playground" className="sec pg" aria-labelledby="playground-title">
      <div className="wrap">
        <p className="kicker">Playground</p>
        <h2 id="playground-title" className="h2" data-split>
          Say hello <em>right here.</em>
        </h2>
        <div className="pg-grid">
          <div className="pg-stage">
            {status !== 'ready' && <img className="pg-poster" src={character.image} alt={character.imageAlt} width={720} height={880} loading="lazy" />}
            <div ref={host} className={`pg-canvas${ready ? ' is-ready' : ''}`} />
            {!ready && (
              <div className="pg-cover">
                {status === 'loading' ? (
                  <p role="status"><Loader2 size={16} className="pg-spin" /> Waking {character.name}</p>
                ) : (
                  <>
                    {status === 'failed' && <p role="alert">{character.name} couldn’t load. Your browser needs WebGL 2 and a connection.</p>}
                    <button type="button" className="btn btn-fill" onClick={() => { setStarted(true); setAttempt((n) => n + 1); }}>
                      <Play size={15} /> {status === 'failed' ? 'Try again' : `Wake ${character.name}`}
                    </button>
                    <small>{RIG_MB[id]} MB download</small>
                  </>
                )}
              </div>
            )}
          </div>

          <div className="pg-panel">
            <p className="pg-note">
              The same rigs and animation as the app. Move your pointer and they follow it. This is a puppet, not a chat:
              conversation, memory and real voices need Hikari on your Mac.
            </p>
            <div className="pg-group" role="group" aria-label="Character">
              <span className="pg-label">Character</span>
              <div className="pg-chips">
                {CAST_CHARACTERS.map((c) => (
                  <button key={c.id} type="button" aria-pressed={c.id === id} onClick={() => setId(c.id)}>{c.name}</button>
                ))}
              </div>
            </div>
            <div className="pg-group" role="group" aria-label="Mood">
              <span className="pg-label">Mood</span>
              <div className="pg-chips">
                {MOODS.map((m) => (
                  <button key={m.id} type="button" disabled={!ready} onClick={() => stage.current?.feel(m.id)}>{m.label}</button>
                ))}
              </div>
            </div>
            {ready && (
              <div className="pg-group" role="group" aria-label="Moves">
                <span className="pg-label">Moves</span>
                <div className="pg-chips">
                  {moves.map((m) => <button key={m} type="button" onClick={() => stage.current?.play(m)}>{moveLabel(m)}</button>)}
                </div>
              </div>
            )}
            <form className="pg-group" onSubmit={talk}>
              <label className="pg-label" htmlFor="pg-line">Give {character.name} a line</label>
              <div className="pg-say">
                <input id="pg-line" value={line} maxLength={MAX_LINE} placeholder={character.samples.hinglish} autoComplete="off" onChange={(e) => setLine(e.target.value)} />
                <button type="submit" className="btn btn-line" disabled={!ready}>
                  {talking ? <><Square size={13} /> Stop</> : 'Say it'}
                </button>
              </div>
              <small role="status">
                {voiceless
                  ? 'Your browser has no on-device voice for this line, so only the lips move.'
                  : 'Uses a voice already on your device. What you type stays in this page.'}
              </small>
            </form>
          </div>
        </div>
      </div>
    </section>
  );
}
