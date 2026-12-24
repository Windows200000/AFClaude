// A made-up `navigator.credentials` and the options the server would send. Only tests import it.
import type { CreationOptions, RequestOptions } from "../api/types.gen.ts";
import type { CredentialSource } from "../auth/webauthn.ts";

export const CREATION: CreationOptions = {
  rp: { id: "dashboard.example", name: "AFClaude" },
  user: { id: "AQID", name: "sam", displayName: "sam" },
  challenge: "-_8AAQ",
  pubKeyCredParams: [{ type: "public-key", alg: -7 }],
  timeout: 300_000,
  excludeCredentials: [{ type: "public-key", id: "BAU", transports: ["usb", "nfc"] }],
  authenticatorSelection: { residentKey: "required", requireResidentKey: true, userVerification: "required" },
  attestation: "direct",
  extensions: { credProps: true },
};

export const REQUEST: RequestOptions = {
  challenge: "-_8AAQ", rpId: "dashboard.example", timeout: 300_000, userVerification: "required",
  allowCredentials: [{ type: "public-key", id: "BAU", transports: [] }],
};

export const bytes = (...values: number[]): ArrayBuffer => Uint8Array.from(values).buffer;

function credential(response: object): Credential {
  return {
    id: "BwgJ", rawId: bytes(7, 8, 9), type: "public-key", authenticatorAttachment: "platform",
    response: { clientDataJSON: bytes(1), ...response },
    // an extension result the server knows nothing about: it must not be sent
    getClientExtensionResults: () => ({ credProps: { rk: true }, appid: true }),
  } as unknown as Credential;
}

export const created = (): Credential => credential({
  attestationObject: bytes(2), getTransports: () => ["internal", "Not A Transport"],
});

export const asserted = (): Credential => credential({
  authenticatorData: bytes(3), signature: bytes(4), userHandle: bytes(5),
});

/** Answers each ceremony with a passkey, or fails it with the DOMException named in `refuse`. */
export class FakeAuthenticator implements CredentialSource {
  refuse: string | null = null;
  /** The browser's window stays open until the page ends the request. */
  hold = false;
  /** Requests the page ended. */
  aborted = 0;
  readonly asked: CredentialCreationOptions[] = [];
  readonly challenged: CredentialRequestOptions[] = [];

  private ended(signal: AbortSignal | undefined): Promise<never> {
    return new Promise((_, reject) => signal?.addEventListener("abort", () => {
      this.aborted += 1;
      reject(signal.reason);
    }));
  }

  async create(options: CredentialCreationOptions): Promise<Credential | null> {
    this.asked.push(options);
    if (this.hold) await this.ended(options.signal);
    if (this.refuse !== null) throw new DOMException("made up", this.refuse);
    return created();
  }

  async get(options: CredentialRequestOptions): Promise<Credential | null> {
    this.challenged.push(options);
    if (this.hold) await this.ended(options.signal);
    if (this.refuse !== null) throw new DOMException("made up", this.refuse);
    return asserted();
  }
}
