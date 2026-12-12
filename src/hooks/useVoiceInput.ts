import { ticketedWsUrl } from "@/lib/wsTicket";
import { useCallback, useRef, useState } from "react";

// Server-side speech recognition for the standalone mic button: Novita
// (MiniMax asr-1.0 served by Novita) since 2026-12-12 — previously Sarvam Saaras
// v3, before that Google Chirp, and originally browser SpeechRecognition (there
// is NO browser-recognition fallback). Public contract is unchanged — every
// field/method below has the same name, type and behavior, so ReportPanel.tsx's
// VoiceSection needs zero changes.
//
// Audio pipeline: mic -> AudioWorklet (public/audio/pcm16-worklet.js, converts
// to mono PCM16 @ 16kHz) -> WebSocket (binary frames) -> backend /ws/voice
// (severity_engine/voice_stream.py). The backend segments the stream into
// utterances (energy VAD) and transcribes each one with Novita — incremental
// file-based transcription, not native streaming — sending back JSON text
// frames: {"type":"final","text":string} per utterance shortly after the
// speaker pauses, or {"type":"error","message":string}. No interim partials are
// produced, so interimTranscript simply stays empty (contract unchanged).
// The plain text-mode STT accepts en-IN/hi-IN/as-IN (Assamese unverified);
// its UI selector stays EN/HI as before.
export type VoiceLocale = "en-IN" | "hi-IN" | "as-IN";

export interface UseVoiceInput {
  supported: boolean;
  listening: boolean;
  transcript: string;
  interimTranscript: string;
  error: string | null;
  start: (locale: VoiceLocale) => void;
  stop: () => void;
  clearTranscript: () => void;
}

const ERROR_MSGS: Record<string, string> = {
  "not-allowed": "Microphone access denied. Check browser permissions and try again.",
  "audio-capture": "Microphone not found or unavailable on this device.",
  "network": "Network error — check your connection and try again.",
  "not-configured": "Voice recognition is not configured for this deployment.",
};

const WORKLET_URL = "/audio/pcm16-worklet.js";
const WORKLET_NAME = "pcm16-processor";
const TARGET_SAMPLE_RATE = 16000;
// Sent as a text frame to tell the server "no more audio is coming" without
// closing the socket — closing immediately races the server's in-flight
// final transcript and can silently drop it (confirmed while testing: a
// full sentence never made it back because the client had already hung up).
const END_OF_AUDIO_SIGNAL = "__end__";
// Safety net: force-close if the server hasn't closed on its own by then
// (e.g. it hung, or the end-of-audio signal never arrived). The server flushes
// the last utterance through one Novita transcription request and bounds that
// wait itself (VOICE_STT_FINAL_WAIT_S, 12 s) — this must stay above it.
const STOP_GRACE_MS = 15000;

interface TranscriptEvent {
  type: "interim" | "final" | "error";
  text?: string;
  message?: string;
}

// The selected locale applies
// to the whole recording session, same as the previous browser-API hook's
// per-session `rec.lang`, so it's passed as a query param on the WS URL.
// Same-origin /ws/voice with a fresh single-use ticket (src/lib/wsTicket.ts).
function getVoiceStreamUrl(locale: VoiceLocale) {
  return ticketedWsUrl("/ws/voice", "voice", { locale });
}

function isSupported(): boolean {
  if (typeof window === "undefined") return false;
  return (
    !!navigator.mediaDevices?.getUserMedia &&
    typeof AudioContext !== "undefined" &&
    typeof AudioWorkletNode !== "undefined" &&
    typeof WebSocket !== "undefined"
  );
}

export function useVoiceInput(): UseVoiceInput {
  // Safe here — this hook is only called inside a dynamic-imported (ssr:false) client component.
  const [supported] = useState(isSupported);
  const [listening, setListening] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [interimTranscript, setInterimTranscript] = useState("");
  const [error, setError] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const workletNodeRef = useRef<AudioWorkletNode | null>(null);
  // Guards against a stale async start() (e.g. two rapid taps) tearing down
  // a newer session's resources, or writing state after stop() already ran.
  const sessionIdRef = useRef(0);

  const stopCapture = useCallback(() => {
    // Stops the mic/audio pipeline only — deliberately leaves the WebSocket
    // alone so a caller can decide whether to close it immediately (hard
    // error) or let the server drain its final result first (normal stop).
    workletNodeRef.current?.port.close();
    workletNodeRef.current?.disconnect();
    workletNodeRef.current = null;

    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;

    if (audioContextRef.current && audioContextRef.current.state !== "closed") {
      audioContextRef.current.close().catch(() => {
        /* already closing/closed — nothing to do */
      });
    }
    audioContextRef.current = null;
  }, []);

  // Immediate, unconditional teardown including the socket — used for hard-
  // error paths where there's no in-flight transcript worth waiting for.
  const teardown = useCallback(() => {
    stopCapture();
    if (wsRef.current) {
      const ws = wsRef.current;
      wsRef.current = null;
      // Avoid firing onclose's state updates for a socket we're deliberately closing.
      ws.onclose = null;
      ws.onerror = null;
      ws.onmessage = null;
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
        ws.close();
      }
    }
  }, [stopCapture]);

  const stop = useCallback(() => {
    sessionIdRef.current += 1; // invalidate any in-flight start()
    stopCapture();

    const ws = wsRef.current;
    if (!ws) {
      setListening(false);
      setInterimTranscript("");
      return;
    }
    if (ws.readyState === WebSocket.OPEN) {
      ws.send(END_OF_AUDIO_SIGNAL);
      setTimeout(() => {
        if (wsRef.current === ws && ws.readyState === WebSocket.OPEN) {
          ws.close(); // safety net — server should have closed by now
        }
      }, STOP_GRACE_MS);
    } else {
      wsRef.current = null;
      setListening(false);
      setInterimTranscript("");
    }
    // listening/interimTranscript for the normal path are updated by
    // ws.onclose once the server has flushed the final transcript and closed.
  }, [stopCapture]);

  const start = useCallback(
    (locale: VoiceLocale) => {
      if (!supported) {
        setError(ERROR_MSGS["audio-capture"]);
        return;
      }
      const sessionId = ++sessionIdRef.current;
      const isStale = () => sessionId !== sessionIdRef.current;

      setError(null);
      setInterimTranscript("");

      void (async () => {
        let stream: MediaStream;
        try {
          stream = await navigator.mediaDevices.getUserMedia({
            audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
          });
        } catch (err) {
          if (isStale()) return;
          const name = err instanceof DOMException ? err.name : "";
          setError(
            name === "NotAllowedError" || name === "PermissionDeniedError"
              ? ERROR_MSGS["not-allowed"]
              : name === "NotFoundError" || name === "DevicesNotFoundError"
                ? ERROR_MSGS["audio-capture"]
                : "Could not access the microphone. Check your device and try again."
          );
          return;
        }
        if (isStale()) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;

        const ticketed = await getVoiceStreamUrl(locale);
        if (isStale()) return;
        if ("error" in ticketed) {
          stream.getTracks().forEach((t) => t.stop());
          streamRef.current = null;
          setError(
            ticketed.error === "not-configured"
              ? ERROR_MSGS["not-configured"]
              : "Could not reach the speech service. Check your connection and try again."
          );
          return;
        }
        const ws = new WebSocket(ticketed.url);
        ws.binaryType = "arraybuffer";
        wsRef.current = ws;

        ws.onmessage = (event: MessageEvent<string>) => {
          if (isStale()) return;
          let msg: TranscriptEvent;
          try {
            msg = JSON.parse(event.data) as TranscriptEvent;
          } catch {
            return; // ignore malformed frames
          }
          if (msg.type === "final" && msg.text) {
            const finalText = msg.text;
            setTranscript((prev) => (prev ? prev + " " + finalText.trim() : finalText.trim()));
            setInterimTranscript("");
          } else if (msg.type === "interim") {
            setInterimTranscript(msg.text ?? "");
          } else if (msg.type === "error") {
            setError(msg.message ?? "Speech recognition error.");
          }
        };

        ws.onerror = () => {
          if (isStale()) return;
          setError(ERROR_MSGS["network"]);
        };

        ws.onclose = () => {
          if (wsRef.current === ws) wsRef.current = null;
          if (isStale()) return;
          setListening(false);
          setInterimTranscript("");
        };

        ws.onopen = () => {
          void (async () => {
            try {
              const audioContext = new AudioContext();
              if (isStale()) {
                audioContext.close().catch(() => {});
                return;
              }
              audioContextRef.current = audioContext;
              await audioContext.audioWorklet.addModule(WORKLET_URL);
              if (isStale()) return;

              const source = audioContext.createMediaStreamSource(stream);
              const workletNode = new AudioWorkletNode(audioContext, WORKLET_NAME, {
                processorOptions: { targetSampleRate: TARGET_SAMPLE_RATE },
              });
              workletNodeRef.current = workletNode;

              workletNode.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
                if (ws.readyState === WebSocket.OPEN) {
                  ws.send(e.data);
                }
              };

              // Deliberately not connecting workletNode to audioContext.destination —
              // we only want to capture audio, never play the mic back out.
              source.connect(workletNode);

              setListening(true);
            } catch {
              if (isStale()) return;
              setError("Could not start audio capture in this browser.");
              teardown(); // hard failure — no in-flight transcript worth waiting for
            }
          })();
        };
      })();
    },
    [supported, teardown]
  );

  const clearTranscript = useCallback(() => {
    setTranscript("");
    setInterimTranscript("");
    setError(null);
  }, []);

  return { supported, listening, transcript, interimTranscript, error, start, stop, clearTranscript };
}
