// Sound at a message box: recorded in the page (getUserMedia and MediaRecorder), its level flowing as
// paint, and played back through Web Audio, so no blob: address has to be allowed by the page's policy.
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { motionLevel } from "../motion.ts";
import { askMicrophone, micNotice, type MicFailure } from "./microphone.ts";
import { Tooltip } from "./tooltip.ts";
import { note, tip } from "../views/explain.ts";

/** The first one this browser records; none: its own choice. */
const TYPES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"];

export function soundType(): string | undefined {
  return TYPES.find((type) => MediaRecorder.isTypeSupported?.(type) === true);
}

export function soundName(type: string, at: Date): string {
  const ending = type.includes("mp4") ? "m4a" : type.includes("ogg") ? "ogg" : "webm";
  const two = (n: number): string => String(n).padStart(2, "0");
  return `sound-${two(at.getHours())}${two(at.getMinutes())}${two(at.getSeconds())}.${ending}`;
}

export function clock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

export function newAudio(): AudioContext | null {
  if (typeof AudioContext === "undefined") return null;
  const audio = new AudioContext();
  void audio.resume?.();
  return audio;
}

/** Samples of the level, as many as the strip holds, and how often one is taken. */
const KEPT = 40;
const EVERY_MS = 70;

/** One body of paint, as thick as the sound was loud, the newest at the right with a round head. Without
 * motion only the level of this moment. */
export function paint(canvas: HTMLCanvasElement, levels: readonly number[], still: boolean): void {
  const pen = canvas.getContext("2d");
  if (pen === null) return;
  // drawn at the size it is shown, or the round head would be squashed
  if (canvas.clientWidth > 0 && canvas.width !== canvas.clientWidth) canvas.width = canvas.clientWidth;
  const { width, height } = canvas;
  const middle = height / 2;
  const half = (level: number): number => 2 + Math.min(1, level) * (middle - 3);
  pen.clearRect(0, 0, width, height);
  pen.fillStyle = getComputedStyle(canvas).color;
  const now = levels[levels.length - 1] ?? 0;
  if (still) {
    pen.fillRect(0, middle - 4, width * Math.max(0.03, Math.min(1, now)), 8);
    return;
  }
  const head = half(now);
  const end = width - head;
  const step = end / (KEPT - 1);
  const x = (index: number): number => end - (levels.length - 1 - index) * step;
  const side = (sign: 1 | -1, order: readonly number[]): void => {
    for (const index of order) {
      const next = levels[index] ?? 0;
      pen.quadraticCurveTo(x(index) - (sign * step) / 2, middle - sign * half(next), x(index),
        middle - sign * half(next));
    }
  };
  const order = levels.map((_, index) => index);
  pen.beginPath();
  pen.moveTo(x(0), middle);
  side(1, order);
  pen.arc(end, middle, head, -Math.PI / 2, Math.PI / 2);
  side(-1, [...order].reverse());
  pen.closePath();
  pen.fill();
}

/** Loudness from 0 to 1 of one look at the microphone (bytes around 128). */
export function loudness(samples: Uint8Array): number {
  let sum = 0;
  for (const sample of samples) sum += ((sample - 128) / 128) ** 2;
  return Math.min(1, Math.sqrt(sum / Math.max(1, samples.length)) * 4);
}

export interface RecorderProps {
  /** Made while the press was handled, or it would stay silent. */
  readonly audio: AudioContext | null;
  readonly onDone: (file: File) => void;
  /** Said to the person; `failure` where the microphone did not come. */
  readonly onFail: (text: string, failure?: MicFailure) => void;
  readonly onDiscard: () => void;
}

export function Recorder(props: RecorderProps) {
  const [recording, setRecording] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const strip = useRef<HTMLCanvasElement | null>(null);
  const made = useRef<MediaRecorder | null>(null);
  const latest = useRef(props);
  latest.current = props;

  useEffect(() => {
    let gone = false;
    let timer: ReturnType<typeof setInterval> | undefined;
    let stream: MediaStream | null = null;
    const end = (): void => {
      if (timer !== undefined) clearInterval(timer);
      stream?.getTracks().forEach((track) => track.stop());
      void latest.current.audio?.close();
    };
    const start = async (): Promise<void> => {
      const answer = await askMicrophone();
      if (answer.stream === null) {
        if (!gone) latest.current.onFail(micNotice(answer.failure), answer.failure);
        return;
      }
      stream = answer.stream;
      if (gone) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const type = soundType();
      const recorder = new MediaRecorder(stream, type === undefined ? undefined : { mimeType: type });
      made.current = recorder;
      const chunks: Blob[] = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onstop = () => {
        end();
        if (gone) return;
        const blob = new Blob(chunks, { type: recorder.mimeType });
        if (blob.size === 0) latest.current.onFail("Nothing was recorded.");
        else latest.current.onDone(new File([blob], soundName(blob.type, new Date()), { type: blob.type }));
      };
      recorder.onerror = () => {
        gone = true;
        end();
        latest.current.onFail("The recording broke off.");
      };
      recorder.start();
      setRecording(true);
      const audio = latest.current.audio;
      const ear = audio?.createAnalyser();
      if (audio && ear) {
        ear.fftSize = 512;
        audio.createMediaStreamSource(stream).connect(ear);
      }
      const samples = new Uint8Array(ear?.fftSize ?? 0);
      const levels: number[] = [];
      const began = Date.now();
      timer = setInterval(() => {
        setSeconds(Math.floor((Date.now() - began) / 1000));
        ear?.getByteTimeDomainData(samples);
        levels.push(ear ? loudness(samples) : 0);
        if (levels.length > KEPT) levels.shift();
        const canvas = strip.current;
        if (canvas !== null && typeof canvas.getContext === "function") {
          paint(canvas, levels, motionLevel() === "off");
        }
      }, EVERY_MS);
    };
    start().catch((error: unknown) => {
      end();
      if (!gone) latest.current.onFail(`Recording did not start (${error instanceof Error ? error.name : String(error)}).`);
    });
    return () => {
      gone = true;
      end();
    };
  }, []);

  return h("div", { className: "recorder" }, [
    note("span", tip("Recording sound.", "The paint is as thick as what the microphone hears."),
      { className: "recorder-time", role: "status" }, recording ? clock(seconds) : "Waiting for the microphone…"),
    h("canvas", { ref: strip, className: "recorder-paint", width: 320, height: 40, "aria-hidden": "true" }),
    recording
      ? h(Tooltip, { control: true, short: "Ends the recording.",
        verbose: "It is added to your message, where you can listen to it or take it off.",
        children: h("button", { type: "button", className: "button recorder-stop",
          onClick: () => made.current?.stop() }, "Stop") })
      : null,
    h(Tooltip, { control: true, short: "Throws the recording away.", verbose: "Nothing is added.",
      children: h("button", { type: "button", className: "chosen-remove", "aria-label": "Throw the recording away",
        onClick: () => props.onDiscard() }, "✕") }),
  ]);
}

/** Plays a chosen sound, the paint running across the button as long as it lasts. */
export function Listen(props: { readonly file: File }) {
  const [playing, setPlaying] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const stop = useRef<(() => void) | null>(null);
  useEffect(() => () => stop.current?.(), []);
  const press = (): void => {
    if (stop.current !== null) {
      stop.current();
      return;
    }
    const audio = newAudio();
    if (audio === null) {
      setFailed(true);
      return;
    }
    let ended = false;
    stop.current = () => {
      ended = true;
      stop.current = null;
      setPlaying(null);
      void audio.close();
    };
    setPlaying(0);
    setFailed(false);
    props.file.arrayBuffer().then((bytes) => audio.decodeAudioData(bytes)).then((sound) => {
      if (ended) return;
      const source = audio.createBufferSource();
      source.buffer = sound;
      source.connect(audio.destination);
      source.onended = () => stop.current?.();
      source.start();
      setPlaying(sound.duration);
    }).catch(() => {
      stop.current?.();
      setFailed(true);
    });
  };
  return h("span", { className: "listen" }, [
    h(Tooltip, { control: true, short: playing === null ? "Plays this sound." : "Stops the sound.",
      verbose: "Played on your device; nothing is sent.",
      children: h("button", { type: "button", className: "listen-button", onClick: press,
        "aria-label": `${playing === null ? "Play" : "Stop"} ${props.file.name}` }, [
        playing === null || playing === 0 ? null
          : h("span", { className: "listen-paint", style: `animation-duration:${playing}s`, "aria-hidden": "true" }),
        h("span", { className: "listen-word press-text" }, playing === null ? "Play" : "Stop"),
      ]) }),
    failed ? note("span", tip("This browser can't play it here.", "The file is attached all the same."),
      { className: "listen-failed", role: "status" }, "Can't play it here") : null,
  ]);
}
