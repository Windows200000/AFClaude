import assert from "node:assert/strict";
import { test } from "node:test";
import { CREATION, FakeAuthenticator, REQUEST, bytes } from "../testing/passkeys.ts";
import { browserCredentials, createPasskey, fromBase64Url, getPasskey, toBase64Url,
  type CredentialSource } from "./webauthn.ts";

const OPEN = new AbortController().signal;

test("bytes go to base64url and back, without padding", () => {
  for (let length = 0; length < 70; length += 1) {
    const data = Uint8Array.from({ length }, (_, i) => (i * 97 + 251) % 256);
    const text = toBase64Url(data.buffer);
    assert.match(text, /^[A-Za-z0-9_-]*$/);
    assert.equal(text, Buffer.from(data).toString("base64url"));
    assert.deepEqual(new Uint8Array(fromBase64Url(text)), data);
  }
  // a padded one is read too
  assert.deepEqual(new Uint8Array(fromBase64Url("AQI=")), Uint8Array.from([1, 2]));
});

test("the server's creation options reach the browser as bytes", async () => {
  const authenticator = new FakeAuthenticator();
  await createPasskey(authenticator, CREATION, OPEN);
  const publicKey = authenticator.asked[0]?.publicKey;
  assert.ok(publicKey !== undefined);
  assert.deepEqual(publicKey, {
    ...CREATION,
    user: { id: bytes(1, 2, 3), name: "sam", displayName: "sam" },
    challenge: bytes(251, 255, 0, 1),
    excludeCredentials: [{ type: "public-key", id: bytes(4, 5), transports: ["usb", "nfc"] }],
  });
});

test("a new passkey is sent in the server's exact shape", async () => {
  assert.deepEqual(await createPasskey(new FakeAuthenticator(), CREATION, OPEN), {
    ok: true,
    credential: {
      id: "BwgJ", rawId: "BwgJ", type: "public-key", authenticatorAttachment: "platform",
      clientExtensionResults: { credProps: { rk: true } },
      response: { clientDataJSON: "AQ", attestationObject: "Ag", transports: ["internal"] },
    },
  });
});

test("a signature is sent in the server's exact shape", async () => {
  const authenticator = new FakeAuthenticator();
  assert.deepEqual(await getPasskey(authenticator, REQUEST, OPEN), {
    ok: true,
    credential: {
      id: "BwgJ", rawId: "BwgJ", type: "public-key", authenticatorAttachment: "platform",
      clientExtensionResults: { credProps: { rk: true } },
      response: { clientDataJSON: "AQ", authenticatorData: "Aw", signature: "BA", userHandle: "BQ" },
    },
  });
  // no transports known: none named
  assert.deepEqual(authenticator.challenged[0]?.publicKey?.allowCredentials, [{ type: "public-key", id: bytes(4, 5) }]);
});

test("the browser's refusals read as what happened", async () => {
  const authenticator = new FakeAuthenticator();
  const said = async (name: string): Promise<string> => {
    authenticator.refuse = name;
    const result = await createPasskey(authenticator, CREATION, OPEN);
    assert.ok(!result.ok);
    return result.message;
  };
  const cancelled = async (name: string): Promise<boolean> => {
    authenticator.refuse = name;
    const result = await createPasskey(authenticator, CREATION, OPEN);
    return !result.ok && result.cancelled;
  };
  assert.deepEqual([await cancelled("NotAllowedError"), await cancelled("AbortError"), await cancelled("SecurityError"),
    await cancelled("InvalidStateError")], [true, true, false, false]);
  assert.match(await said("NotAllowedError"), /cancelled or took too long/);
  assert.match(await said("InvalidStateError"), /already holds a passkey/);
  assert.match(await said("ConstraintError"), /can't be used/);
  assert.match(await said("SecurityError"), /AFClaude's own address/);
  assert.match(await said("UnknownError"), /\(UnknownError\)/);
});

test("what browsers and password managers leave out or write their own way", async () => {
  const buffers = { clientDataJSON: bytes(1), attestationObject: bytes(2), authenticatorData: bytes(3),
    signature: bytes(4) };
  const odd = (response: object, extensions: object): CredentialSource => {
    const credential = { id: "BwgJ==", rawId: bytes(7, 8, 9), type: "public-key", response: { ...buffers, ...response },
      getClientExtensionResults: () => extensions } as unknown as Credential;
    return { create: async () => credential, get: async () => credential };
  };
  // no getTransports, no authenticatorAttachment, no credProps (older Safari and Firefox)
  assert.deepEqual(await createPasskey(odd({}, {}), CREATION, OPEN), { ok: true, credential: {
    id: "BwgJ", rawId: "BwgJ", type: "public-key", authenticatorAttachment: null, clientExtensionResults: {},
    response: { clientDataJSON: "AQ", attestationObject: "Ag", transports: [] } } });
  // as the second step a key may give no user handle; empty means the same, and the server would refuse ""
  for (const userHandle of [null, undefined, bytes()]) {
    const signed = await getPasskey(odd({ userHandle }, { credProps: { rk: null } }), REQUEST, OPEN);
    assert.ok(signed.ok);
    assert.equal(signed.credential.response.userHandle, null);
    assert.deepEqual(signed.credential.clientExtensionResults, {});
  }
});

test("no answer from the browser is said too", async () => {
  const none: CredentialSource = { create: async () => null, get: async () => null };
  assert.deepEqual(await getPasskey(none, REQUEST, OPEN), { ok: false, message: "The browser gave no passkey back.",
    cancelled: false });
});

test("no passkey support is seen", () => {
  // node has a `navigator` but no PublicKeyCredential, like an old browser or a page without https
  assert.equal(browserCredentials(), null);
});
