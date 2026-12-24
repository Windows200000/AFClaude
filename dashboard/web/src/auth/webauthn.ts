// The passkey ceremonies as the browser runs them (docs/phase6b_plan.md §3.11): the server's options,
// which carry bytes as base64url, into what `navigator.credentials` takes, and its answer back into the
// exact shapes the server's models accept. It decides nothing: the server checks everything (§3.4).
import type { AssertionCredential, CreationOptions, PasskeyDescriptor, PasskeyExtensionResults, RegistrationCredential,
  RequestOptions } from "../api/types.gen.ts";

/** `navigator.credentials` as far as it is used; a test passes its own. */
export interface CredentialSource {
  create(options: CredentialCreationOptions): Promise<Credential | null>;
  get(options: CredentialRequestOptions): Promise<Credential | null>;
}

export type Ceremony<T> = { readonly ok: true; readonly credential: T }
  /** `cancelled`: the person closed the browser's request, or let it run out. */
  | { readonly ok: false; readonly message: string; readonly cancelled: boolean };

export const UNSUPPORTED = "This browser can't use passkeys on this page.";

/** null: no passkeys here (an old browser, or a page not served over https). */
export function browserCredentials(): CredentialSource | null {
  return typeof PublicKeyCredential === "undefined" ? null : navigator.credentials ?? null;
}

export function toBase64Url(data: ArrayBuffer): string {
  let binary = "";
  for (const byte of new Uint8Array(data)) binary += String.fromCharCode(byte);
  return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

export function fromBase64Url(text: string): ArrayBuffer {
  const binary = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0)).buffer;
}

function descriptors(list: readonly PasskeyDescriptor[]): PublicKeyCredentialDescriptor[] {
  return list.map(({ type, id, transports }) => ({
    type, id: fromBase64Url(id),
    ...(transports.length === 0 ? {} : { transports: transports as AuthenticatorTransport[] }),
  }));
}

export function creationOptions(options: CreationOptions): PublicKeyCredentialCreationOptions {
  return {
    rp: { id: options.rp.id, name: options.rp.name },
    user: { id: fromBase64Url(options.user.id), name: options.user.name, displayName: options.user.displayName },
    challenge: fromBase64Url(options.challenge),
    pubKeyCredParams: options.pubKeyCredParams.map(({ type, alg }) => ({ type, alg })),
    timeout: options.timeout,
    excludeCredentials: descriptors(options.excludeCredentials),
    authenticatorSelection: { ...options.authenticatorSelection },
    attestation: options.attestation,
    extensions: { credProps: options.extensions.credProps },
  };
}

export function requestOptions(options: RequestOptions): PublicKeyCredentialRequestOptions {
  return {
    challenge: fromBase64Url(options.challenge), rpId: options.rpId, timeout: options.timeout,
    userVerification: options.userVerification, allowCredentials: descriptors(options.allowCredentials),
  };
}

/** Only what the server's models name: they refuse any other field, so an unknown extension result is dropped. */
function extensionResults(credential: PublicKeyCredential): PasskeyExtensionResults {
  const rk = credential.getClientExtensionResults().credProps?.rk;
  return typeof rk === "boolean" ? { credProps: { rk } } : {};
}

function identity(credential: PublicKeyCredential) {
  return {
    // from the bytes: some password managers' own `id` isn't written like the server's
    id: toBase64Url(credential.rawId), rawId: toBase64Url(credential.rawId), type: "public-key" as const,
    clientExtensionResults: extensionResults(credential),
    authenticatorAttachment: credential.authenticatorAttachment ?? null,
  };
}

export function registrationCredential(credential: PublicKeyCredential): RegistrationCredential {
  const response = credential.response as AuthenticatorAttestationResponse;
  // how the key is reached, to ask for it the same way later; the server takes eight short names at most
  const transports = typeof response.getTransports === "function"
    ? response.getTransports().filter((name) => /^[a-z0-9-]{1,32}$/.test(name)).slice(0, 8) : [];
  return {
    ...identity(credential),
    response: {
      clientDataJSON: toBase64Url(response.clientDataJSON),
      attestationObject: toBase64Url(response.attestationObject),
      transports,
    },
  };
}

export function assertionCredential(credential: PublicKeyCredential): AssertionCredential {
  const response = credential.response as AuthenticatorAssertionResponse;
  // no user handle: null by the standard, but empty or left out by some browsers and older keys
  const handle = response.userHandle ?? null;
  return {
    ...identity(credential),
    response: {
      clientDataJSON: toBase64Url(response.clientDataJSON),
      authenticatorData: toBase64Url(response.authenticatorData),
      signature: toBase64Url(response.signature),
      userHandle: handle === null || handle.byteLength === 0 ? null : toBase64Url(handle),
    },
  };
}

/** The browser cancels and times out under the same name. */
const CANCELLED: readonly string[] = ["NotAllowedError", "AbortError"];

/** What the browser's refusal means to the person. */
function refusal(name: string): string {
  switch (name) {
    case "NotAllowedError":
    case "AbortError": return "Nothing was done: the passkey request was cancelled or took too long.";
    case "InvalidStateError": return "That device or key already holds a passkey for this account. Use another one.";
    case "ConstraintError":
    case "NotSupportedError":
      return "That device or key can't be used: it can't keep a passkey protected by a PIN or fingerprint.";
    case "SecurityError": return "Passkeys only work at AFClaude's own address. Open it there.";
    default: return `The browser couldn't finish the passkey step (${name}).`;
  }
}

async function ceremony<T>(run: () => Promise<Credential | null>,
  convert: (credential: PublicKeyCredential) => T): Promise<Ceremony<T>> {
  try {
    const credential = await run();
    if (credential === null) return { ok: false, message: "The browser gave no passkey back.", cancelled: false };
    return { ok: true, credential: convert(credential as PublicKeyCredential) };
  } catch (error) {
    const name = error instanceof Error ? error.name : "unknown error";
    return { ok: false, message: refusal(name), cancelled: CANCELLED.includes(name) };
  }
}

/** `signal` ends the browser's request when the person went another way. */
export function createPasskey(source: CredentialSource, options: CreationOptions, signal: AbortSignal):
  Promise<Ceremony<RegistrationCredential>> {
  return ceremony(() => source.create({ publicKey: creationOptions(options), signal }), registrationCredential);
}

export function getPasskey(source: CredentialSource, options: RequestOptions, signal: AbortSignal):
  Promise<Ceremony<AssertionCredential>> {
  return ceremony(() => source.get({ publicKey: requestOptions(options), signal }), assertionCredential);
}
