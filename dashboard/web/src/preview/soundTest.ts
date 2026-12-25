// "Record sound in the page" of the File test screen: getUserMedia and MediaRecorder, played back from a
// blob: address (the preview's CSP allows that for media). Nothing is sent anywhere.
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { formatSize } from "../components/attach.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "../views/explain.ts";

/** Why the browser refused, in words that say what to do. `forbidden`: the page's own headers. */
export function micError(name: string, forbidden: boolean): string {
  if (forbidden) return "This site's headers forbid the microphone.";
  if (name === "NotAllowedError") {
    return "The microphone is blocked: refused here, or for the browser in the phone's settings.";
  }
  if (name === "NotFoundError") return "No microphone was found.";
  if (name === "NotReadableError") return "Another app is using the microphone.";
  return `The microphone failed (${name}).`;
}

interface PolicyDocument {
  readonly featurePolicy?: { allowsFeature(feature: string): boolean };
}

export function SoundTest(props: { readonly onResult: (result: string) => void }) {
  const [state, setState] = useState<"idle" | "starting" | "recording">("idle");
  const [said, setSaid] = useState("");
  const [sound, setSound] = useState<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const gone = useRef(false);

  useEffect(() => () => {
    gone.current = true;
    recorder.current?.stream.getTracks().forEach((track) => track.stop());
  }, []);
  useEffect(() => () => {
    if (sound !== null) URL.revokeObjectURL(sound);
  }, [sound]);

  const fail = (text: string, short: string): void => {
    setSaid(text);
    setState("idle");
    props.onResult(short);
  };

  const start = async (): Promise<void> => {
    if (navigator.mediaDevices?.getUserMedia === undefined || typeof MediaRecorder === "undefined") {
      fail("This browser can't record here (it needs https).", "not available");
      return;
    }
    setState("starting");
    setSaid("");
    setSound(null);
    const forbidden = (document as PolicyDocument).featurePolicy?.allowsFeature("microphone") === false;
    let stream: MediaStream | null = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (gone.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const made = new MediaRecorder(stream);
      const chunks: Blob[] = [];
      made.ondataavailable = (event) => chunks.push(event.data);
      made.onstop = () => {
        made.stream.getTracks().forEach((track) => track.stop());
        if (gone.current) return;
        const blob = new Blob(chunks, { type: made.mimeType });
        setState("idle");
        if (blob.size === 0) {
          fail("The recording is empty.", "empty");
          return;
        }
        setSound(URL.createObjectURL(blob));
        setSaid(`${made.mimeType}, ${formatSize(blob.size)}`);
        props.onResult(`ok ${made.mimeType} ${formatSize(blob.size)}`);
      };
      recorder.current = made;
      made.start();
      setState("recording");
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop());
      const name = error instanceof Error ? error.name : String(error);
      fail(micError(name, forbidden), forbidden ? "forbidden by the site" : name);
    }
  };

  return h("section", { className: "filetest-item" }, [
    note("h2", tip("Sound recorded by the page itself.", "Would replace the phone's recorder."), {},
      "Record sound in the page"),
    h(Tooltip, { control: true, short: state === "recording" ? "Ends the recording." : "Starts the microphone.",
      verbose: "The browser asks first. The sound stays on your phone.",
      children: h("button", {
        type: "button", className: "filetest-button", "aria-pressed": state === "recording" ? "true" : "false",
        disabled: state === "starting",
        onClick: () => {
          if (state === "recording") recorder.current?.stop();
          else void start();
        },
      }, state === "recording" ? "Stop" : "Record") }),
    said === "" ? null : note("p", tip("What came of the recording.", ""), { role: "status" }, said),
    sound === null ? null : h(Tooltip, { short: "Plays your recording.", verbose: "It was not uploaded.",
      children: h("audio", { controls: true, src: sound,
        onError: () => fail("This browser can't play its own recording.", "can't play") }) }),
  ]);
}
