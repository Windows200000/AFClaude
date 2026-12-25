// "Record sound in the page" of the File test screen: getUserMedia and MediaRecorder, played back from a
// blob: address (the preview's CSP allows that for media). Nothing is sent anywhere.
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { formatSize } from "../components/attach.ts";
import { askMicrophone, canRecord, micNotice, micReport } from "../components/microphone.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note } from "../views/explain.ts";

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
    setState("starting");
    setSaid("");
    setSound(null);
    let stream: MediaStream | null = null;
    try {
      const answer = await askMicrophone();
      if (answer.stream === null) {
        if (!gone.current) fail(micNotice(answer.failure), micReport(answer.failure));
        return;
      }
      stream = answer.stream;
      const permission = `permission ${answer.before} then ${answer.after}`;
      if (gone.current || !canRecord()) {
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
        props.onResult(`ok ${made.mimeType} ${formatSize(blob.size)} (${permission})`);
      };
      recorder.current = made;
      made.start();
      setState("recording");
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop());
      const name = error instanceof Error ? error.name : String(error);
      fail(`Recording did not start (${name}).`, name);
    }
  };

  return h("section", { className: "filetest-item" }, [
    note("h2", "Sound recorded by the page itself, in place of the phone's recorder.", {},
      "Record sound in the page"),
    h(Tooltip, { control: true, text: state === "recording" ? "Ends the recording. The sound stays on your phone."
        : "Starts the microphone; the browser asks first. The sound stays on your phone.",
      children: h("button", {
        type: "button", className: "filetest-button", "data-spot": "record", "aria-pressed": state === "recording" ? "true" : "false",
        disabled: state === "starting",
        onClick: () => {
          if (state === "recording") recorder.current?.stop();
          else void start();
        },
      }, state === "recording" ? "Stop" : "Record") }),
    said === "" ? null : note("p", "What came of the recording.", { role: "status" }, said),
    sound === null ? null : h(Tooltip, { text: "Plays your recording. It was not uploaded.",
      children: h("audio", { controls: true, src: sound,
        onError: () => fail("This browser can't play its own recording.", "can't play") }) }),
  ]);
}
