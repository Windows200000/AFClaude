"""Test kit for dashboard/auth (phase 6b P1/P2; used by test_mds.py and test_passkeys.py), all
offline and synthetic:

  Pki            a test CA hierarchy: roots, intermediates, cross-certificates, TLS leaves,
                 packed-attestation certificates (cryptography's builders)
  make_blob()    an MDS3 blob (compact JWS, x5c header) signed by a Pki leaf; payload() / entry()
                 build the payload in MDS JSON form
  SoftAuthenticator  registrations (packed with x5c, self attestation, none) and assertion
                 authenticator data with chosen flags and counter
  VECTORS        recorded real-device attestations from python-fido2's test suite (TPM / Windows
                 Hello, packed, Apple, Android SafetyNet), under fido2's BSD-2-Clause licence (below)

Needs Python 3.12 with fido2 and cryptography (the .venv); imported only when they are there.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fido2.cose import ES256
from fido2.webauthn import AttestationObject, AttestedCredentialData, AuthenticatorData

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
HOST = "mds.fidoalliance.org"
RP_ID = "afc.example.test"
OID_AAGUID = x509.ObjectIdentifier("1.3.6.1.4.1.45724.1.1.4")
Key = Any   # ec / rsa private key


def b64url(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


# --- PKI -----------------------------------------------------------------------------------------

def ec_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def name(cn: str, *, o: str = "AFClaude Test", c: str = "DE", ou: Optional[str] = None) -> x509.Name:
    attrs = [x509.NameAttribute(NameOID.COUNTRY_NAME, c), x509.NameAttribute(NameOID.ORGANIZATION_NAME, o)]
    if ou:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, ou))
    attrs.append(x509.NameAttribute(NameOID.COMMON_NAME, cn))
    return x509.Name(attrs)


def build(subject: x509.Name, key: Key, issuer: Optional[x509.Certificate], issuer_key: Key, *, ca: bool,
          start: datetime = NOW - timedelta(days=30), end: datetime = NOW + timedelta(days=300),
          dns: Optional[str] = None, server_auth: bool = False, path_len: Optional[int] = None,
          extensions: Sequence[x509.ExtensionType] = ()) -> x509.Certificate:
    pub = key.public_key()
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer.subject if issuer else subject)
         .public_key(pub).serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end)
         .add_extension(x509.BasicConstraints(ca=ca, path_length=path_len if ca else None), critical=True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
             (issuer_key if issuer else key).public_key()), critical=False))
    if ca:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                          data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                          crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    else:
        b = b.add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                          data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                          crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
    if dns:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
    if server_auth:
        b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    for ext in extensions:
        b = b.add_extension(ext, critical=False)
    return b.sign(issuer_key if issuer else key, hashes.SHA256())


def der(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


class Pki:
    """Old root -> (cross) -> new root -> intermediate -> leaf, like FIDO's R3 / R46 move."""

    def __init__(self, *, leaf_rsa: bool = False, host: str = HOST, int_end: Optional[datetime] = None) -> None:
        self.old_key, self.root_key, self.int_key = ec_key(), ec_key(), ec_key()
        self.leaf_key: Key = rsa_key() if leaf_rsa else ec_key()
        self.old_root = build(name("Test Old Root"), self.old_key, None, self.old_key, ca=True,
                              start=NOW - timedelta(days=3000), end=NOW + timedelta(days=3000))
        self.root = build(name("Test Root R46"), self.root_key, None, self.root_key, ca=True,
                          start=NOW - timedelta(days=1000), end=NOW + timedelta(days=5000))
        self.cross = build(name("Test Root R46"), self.root_key, self.old_root, self.old_key, ca=True,
                           start=NOW - timedelta(days=1000), end=NOW + timedelta(days=900))
        self.intermediate = build(name("Test MDS CA"), self.int_key, self.root, self.root_key, ca=True, path_len=0,
                                  end=int_end or NOW + timedelta(days=900), server_auth=True)
        self.leaf = build(name(host), self.leaf_key, self.intermediate, self.int_key, ca=False, dns=host,
                          server_auth=True)

    @property
    def x5c(self) -> list[x509.Certificate]:
        return [self.leaf, self.intermediate]


# --- MDS payload and blob ------------------------------------------------------------------------

def entry(*, aaguid: Optional[str] = None, key_ids: Sequence[bytes] = (), statuses: Sequence[str] = ("FIDO_CERTIFIED_L1",),
          key_protection: Sequence[str] = ("hardware", "secure_element"), roots: Sequence[bytes] = (),
          description: str = "Test Security Key", multi_device: Optional[str] = None,
          drop: Sequence[str] = (), statement: bool = True) -> dict[str, Any]:
    """One MDS entry; `statuses` oldest first, a day apart; `drop` removes statement keys."""
    start = date(2025, 1, 1)
    e: dict[str, Any] = {
        "statusReports": [{"status": s, "effectiveDate": (start + timedelta(days=i)).isoformat()}
                          for i, s in enumerate(statuses)],
        "timeOfLastStatusChange": start.isoformat()}
    if aaguid:
        e["aaguid"] = aaguid
    if key_ids:
        e["attestationCertificateKeyIdentifiers"] = [k.hex() for k in key_ids]
    if statement:
        st: dict[str, Any] = {
            "legalHeader": "test", "description": description, "authenticatorVersion": 1, "schema": 3,
            "upv": [{"major": 1, "minor": 1}], "attestationTypes": ["basic_full"],
            "userVerificationDetails": [[{"userVerificationMethod": "presence_internal"}]],
            "keyProtection": list(key_protection), "matcherProtection": ["on_chip"],
            "attachmentHint": ["external"], "tcDisplay": [],
            "attestationRootCertificates": [base64.b64encode(r).decode() for r in roots],
            "protocolFamily": "fido2"}
        if aaguid:
            st["aaguid"] = aaguid
        if key_ids:
            st["attestationCertificateKeyIdentifiers"] = [k.hex() for k in key_ids]
        if multi_device:
            st["multiDeviceCredentialSupport"] = multi_device
        for k in drop:
            st.pop(k, None)
        e["metadataStatement"] = st
    return e


def payload(entries: Sequence[dict[str, Any]], *, no: int = 291, next_update: date = date(2026, 11, 1)) -> dict[str, Any]:
    return {"legalHeader": "test blob", "no": no, "nextUpdate": next_update.isoformat(), "entries": list(entries)}


def make_blob(body: dict[str, Any], key: Key, x5c: Sequence[x509.Certificate], *, alg: str = "ES256",
              header: Optional[dict[str, Any]] = None, raw_payload: Optional[bytes] = None) -> bytes:
    h: dict[str, Any] = {"alg": alg, "typ": "JWT", "x5c": [base64.b64encode(der(c)).decode() for c in x5c]}
    h.update(header or {})
    signing = b64url(json.dumps(h).encode()) + b"." + b64url(raw_payload if raw_payload is not None
                                                              else json.dumps(body).encode())
    if alg == "ES256":
        r, s = decode_dss_signature(key.sign(signing, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    elif alg == "RS256":
        sig = key.sign(signing, padding.PKCS1v15(), hashes.SHA256())
    elif alg == "HS256":
        import hmac
        sig = hmac.new(b"secret", signing, hashlib.sha256).digest()
    else:
        sig = b""
    return signing + b"." + b64url(sig)


# --- soft authenticator --------------------------------------------------------------------------

class AttestationCa:
    """A maker's attestation root and one batch certificate under it (packed requirements)."""

    def __init__(self, aaguid: bytes, *, with_aaguid_ext: bool = True) -> None:
        self.root_key, self.key = ec_key(), ec_key()
        self.root = build(name("Test Attestation Root", o="Test Maker"), self.root_key, None, self.root_key, ca=True)
        ext = [x509.UnrecognizedExtension(OID_AAGUID, b"\x04\x10" + aaguid)] if with_aaguid_ext else []
        self.cert = build(name("Test Batch", o="Test Maker", ou="Authenticator Attestation"), self.key,
                          self.root, self.root_key, ca=False, extensions=ext)

    @property
    def key_id(self) -> bytes:
        return x509.SubjectKeyIdentifier.from_public_key(self.cert.public_key()).digest


F = AuthenticatorData.FLAG


def flags(*, up: bool = True, uv: bool = True, be: bool = False, bs: bool = False, at: bool = False) -> AuthenticatorData.FLAG:
    f = F(0)
    for on, bit in ((up, F.UP), (uv, F.UV), (be, F.BE), (bs, F.BS), (at, F.AT)):
        if on:
            f |= bit
    return f


def b64text(data: bytes) -> str:
    return b64url(data).decode("ascii")


def _client_data(kind: str, challenge: str, origin: str, cross: bool) -> bytes:
    return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": cross}).encode()


class SoftAuthenticator:
    def __init__(self, aaguid: bytes = b"\x11" * 16, ca: Optional[AttestationCa] = None) -> None:
        self.aaguid, self.ca = aaguid, ca
        self.cred_key = ec_key()
        self.cred_id = os.urandom(32)
        self.rp_hash = hashlib.sha256(RP_ID.encode()).digest()
        self.cross_origin = False

    def register(self, *, fmt: str = "packed", self_attest: bool = False, uv: bool = True, be: bool = False,
                 bs: bool = False, counter: int = 0, tamper: bool = False) -> tuple[AttestationObject, bytes]:
        cdh = os.urandom(32)
        return self._attest(cdh, fmt, self_attest, flags(uv=uv, be=be, bs=bs, at=True), counter, tamper), cdh

    def _attest(self, cdh: bytes, fmt: str, self_attest: bool, bits: AuthenticatorData.FLAG, counter: int,
                tamper: bool) -> AttestationObject:
        cred = AttestedCredentialData.create(self.aaguid, self.cred_id,
                                             ES256.from_cryptography_key(self.cred_key.public_key()))
        ad = AuthenticatorData.create(self.rp_hash, bits, counter, cred)
        if fmt == "none":
            return AttestationObject.create("none", ad, {})
        if fmt != "packed":
            return AttestationObject.create(fmt, ad, {"alg": -7, "sig": b"x"})
        signer = self.cred_key if self_attest or self.ca is None else self.ca.key
        sig = signer.sign(bytes(ad) + cdh, ec.ECDSA(hashes.SHA256()))
        if tamper:
            sig = sig[:-2] + bytes([sig[-2] ^ 1]) + sig[-1:]
        stmt: dict[str, Any] = {"alg": -7, "sig": sig}
        if not (self_attest or self.ca is None):
            stmt["x5c"] = [der(self.ca.cert)]
        return AttestationObject.create("packed", ad, stmt)

    # as the browser answers (PublicKeyCredential.toJSON()), for the endpoints: `options` as they were sent

    def create(self, options: dict[str, Any], origin: str, *, fmt: str = "packed", uv: bool = True,
               be: bool = False, bs: bool = False) -> dict[str, Any]:
        client = _client_data("webauthn.create", options["challenge"], origin, self.cross_origin)
        made = self._attest(hashlib.sha256(client).digest(), fmt, False, flags(uv=uv, be=be, bs=bs, at=True), 0, False)
        self.handle: str = options["user"]["id"]
        return self._credential({"clientDataJSON": b64text(client), "attestationObject": b64text(bytes(made)),
                                 "transports": ["usb"]}, {"credProps": {"rk": True}})

    def get(self, options: dict[str, Any], origin: str, *, counter: int = 1, uv: bool = True, be: bool = False,
            bs: bool = False, handle: Optional[str] = None) -> dict[str, Any]:
        client = _client_data("webauthn.get", options["challenge"], origin, self.cross_origin)
        data = bytes(self.assertion(counter=counter, uv=uv, be=be, bs=bs))
        sig = self.cred_key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._credential({"clientDataJSON": b64text(client), "authenticatorData": b64text(data),
                                 "signature": b64text(sig), "userHandle": handle or self.handle}, {})

    def _credential(self, response: dict[str, Any], extensions: dict[str, Any]) -> dict[str, Any]:
        cred_id = b64text(self.cred_id)
        return {"id": cred_id, "rawId": cred_id, "type": "public-key", "response": response,
                "clientExtensionResults": extensions}

    def assertion(self, *, counter: int, uv: bool = True, be: bool = False, bs: bool = False) -> AuthenticatorData:
        return AuthenticatorData.create(self.rp_hash, flags(uv=uv, be=be, bs=bs), counter)


def uuid_str(aaguid: bytes) -> str:
    h = aaguid.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


# --- recorded attestations -------------------------------------------------------------------------
# The statements, authenticator data and client data hashes below are copied from python-fido2's
# tests/test_attestation.py (2.2.1); the Microsoft TPM root is the one FIDO's metadata lists for
# Windows Hello (AAGUID 08987058-…). fido2's licence for the copied data:
#
# Copyright (c) 2013 Yubico AB
# All rights reserved.
#
#   Redistribution and use in source and binary forms, with or
#   without modification, are permitted provided that the following
#   conditions are met:
#
#    1. Redistributions of source code must retain the above copyright
#       notice, this list of conditions and the following disclaimer.
#    2. Redistributions in binary form must reproduce the above
#       copyright notice, this list of conditions and the following
#       disclaimer in the documentation and/or other materials provided
#       with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS
# FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
# COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT,
# INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
# BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
# LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
# LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
# ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

VECTORS: dict[str, dict[str, Any]] = {
    "tpm": {
        "statement": {
            "alg": -65535,
            "sig": bytes.fromhex("80e564d8cbb236577de68d2e68ecae200a8eaf6992889b5fdc24624a4cb69caaab18df965058fbac39df9714b9c80b9a12d715cfc4dd15ed3a6e191a6d26e7206fd402b0733c2c8b91f62ad44e4d41c940e2e914253b1d1a1c8889b1cdaf668b5449245dc331fab12e0b0dcdfc530cbe1f370e1f2b06c163fbd6177925a1a8998edd2e726989246a1980fa34e6d65d3ca284944cb10254d85db0d8948294fb8174a41206c6b5e36406bae447343f8c9f97420e39f361815dfb268b33ccde5f29e4348a70f95abc30754c839fa7126e5bd882377d6abe3c0c95ba5c21190a5e4fff5380b2c23cc1655e593244019e172ba8284618471d95b92c231c1ffe98ff23"),  # public-check: allow (public test vector)
            "x5c": [
                bytes.fromhex("308204b23082039aa0030201020210789e1a3657344c52bad22ed1ceb1bfaf300d06092a864886f70d01010b05003041313f303d060355040313364e43552d4e54432d4b455949442d39464242373941413046353236323738424544313530393239413731373145393641333542454637301e170d3139303430313038353934305a170d3239303430313038353934305a300030820122300d06092a864886f70d01010105000382010f003082010a0282010100a660d1fe41564c26f943c70ff89fbd9ed6d957191d5ecaf727393d73cfff85e3ccfb9830027fe84b171cc4b0b13811df4d9deff2bce4d8a8f9797169f7b8fc25016d9ba687c003083693716180c8f1eccaa4410a9a7fe07b198ad7ba94ecf744e9bef0273a5e0723a4ac197994ca1ac0e5f5954339700cf14ead419ae7cde8c3e81389771d5fa3d339f8d0856e918fd3746fa9a944d3c1f1c6a4e0ce3f99b5ac5ba05166b3b8695405ae7d3777f9cc8e3ab8570f2191ba4f2cfc4c544337596f48d3d5f5f9ae80575bf9eb81d5c477e99c58854645d587dd0ccdea2b0e3d482e69b326b289e65741e6b2143fc2bca35ca7dd60e554affdcb85000762ff09b0410203010001a38201e5308201e1300e0603551d0f0101ff040403020780300c0603551d130101ff04023000306d0603551d200101ff04633061305f06092b060104018237151f3052305006082b0601050507020230441e420054004300500041002000200054007200750073007400650064002000200050006c006100740066006f0072006d00200020004900640065006e007400690074007930100603551d250409300706056781050803304a0603551d110101ff0440303ea43c303a3138300e060567810502030c0569643a31333010060567810502020c074e5043543678783014060567810502010c0b69643a3445353434333030301f0603551d23041830168014c799ef2371327cb2e9e03838d0a9009fe9ed29e7301d0603551d0e0416041429fb5f05c6187d8463b8b250b8f0ff128fd3a0713081b306082b060105050701010481a63081a33081a006082b0601050507300286819368747470733a2f2f617a637370726f646e637561696b7075626c6973682e626c6f622e636f72652e77696e646f77732e6e65742f6e63752d6e74632d6b657969642d396662623739616130663532363237386265643135303932396137313731653936613335626566372f66383530353438392d303235612d343235322d383239302d3934646532633633643039362e636572300d06092a864886f70d01010b0500038201010084bc4b9ac3ab6c2438bdecdd3d99e6179bfc465995481d856683602bdcf0c26327b8ab77f7b695c8c6aab5f283b079c2936929727b839e5bf08c687a33fc59bf281ebf28e9d04e78fd626573028014028badca038e68361017a4501b18d56a6a73e35f00e043d8febb7a4c719c837bc5cb801efe23570d6c8b40699ba411fe66f6fe5558f7d1c56a7646ba483cd601690a9323caba9257ae561781b13c658083ad1281047d94d4c1ab9759d90a16fbe167cec388e7b67027a20dbc1b88986dbb636107ef91ffec22c413ac5fbfec3de9ee4aa1c6e4c173e43246193890c8b024587fcc8028eb379f515de3c678b11dfb81aef3547c3c6e790577d52f775f9148"),  # public-check: allow (public test vector)
                bytes.fromhex("308205e8308203d0a003020102021333000000a5304bb34bf0bee43e0000000000a5300d06092a864886f70d01010b050030818c310b3009060355040613025553311330110603550408130a57617368696e67746f6e3110300e060355040713075265646d6f6e64311e301c060355040a13154d6963726f736f667420436f72706f726174696f6e313630340603550403132d4d6963726f736f66742054504d20526f6f7420436572746966696361746520417574686f726974792032303134301e170d3136303831383230323032305a170d3239313233313230323032305a3041313f303d060355040313364e43552d4e54432d4b455949442d3946424237394141304635323632373842454431353039323941373137314539364133354245463730820122300d06092a864886f70d01010105000382010f003082010a0282010100e0b963203494ff3b8b93855f4d0086aabf9f5038fe2a2c04311609074565097dd16de61ae1e6086f5d16997dc7ee5342bf9988f6bb73ca614f3f5d8ea084fd047112892ae22db792e2efbe24bcb07fd01af124666db7ad53677e456a95e972a659c04fe3569e882afbf019c3c5890c52d2e81d175f97234fbe341406cbf834cafa76184c077c9bd058fbe14b4032039142128fe985ee6041819eee86a62a43491d11af9d78f08e722a28c0e9b522fed12f172dddfd032a634a6eba2fc90c332997d3ba5f297230cd7d666b6925c0e6ea79b2459f68fc283cd7a09e09973a610fb88eb63bb1cc29e0dc5e033ace6b966c78038c1adc049ef5360ae28696825ed10203010001a382018b30820187300b0603551d0f040403020186301b0603551d250414301206092b06010401823715240605678105080330160603551d20040f300d300b06092b060104018237151f30120603551d130101ff040830060101ff020100301d0603551d0e04160414c799ef2371327cb2e9e03838d0a9009fe9ed29e7301f0603551d230418301680147a8c0ace2f486217e294d1ae55c152ec7174a45630700603551d1f046930673065a063a061865f687474703a2f2f7777772e6d6963726f736f66742e636f6d2f706b696f70732f63726c2f4d6963726f736f667425323054504d253230526f6f742532304365727469666963617465253230417574686f72697479253230323031342e63726c307d06082b060105050701010471306f306d06082b060105050730028661687474703a2f2f7777772e6d6963726f736f66742e636f6d2f706b696f70732f63657274732f4d6963726f736f667425323054504d253230526f6f742532304365727469666963617465253230417574686f72697479253230323031342e637274300d06092a864886f70d01010b050003820201003e91d074e6d6b9719bf13ffd7cd16b733938c092edaa580136ac7d8bb5295242e432f67c3ca5b1c8968b994665e99796a39d579a85cbe6eab02dfce1d08a4ce802b41bf6b00a01533c7cf3b96c7d0b9c0f3a5d2e04350037aea5140a5cc781ca73f370998110bd1031cfa427760920574a5d7709a1765921d61cb36d91d2ce9d3301f0798ae4b23592b080e70bb535cdf57403f96fe6f0ff4c0f0363f785a918a1fd3debfaaaebe6b08724a216b491e95e6e300e3d43e4e156fe3c036afba17ad2b442f904568af1cc3fd9ad1888cbbd9ec98d42e55af5b26fa8790b6b7da677a585fff6ae9018e492742d4e9c5ca1a06990a3abff76c6bc4b1e22d8c226d09a96fdcc12801345b647e15850d10d0cdb609160b1a7a7c2c6f0eb3dbc2fcd42b765fd22a5672b26009b9a83b44388b62cb89e9169a455ff5be5ce8f7bde0420b5d7d24ec254affdc2e7e946c961ec159b6dfc703e3934f9445b00728e137e11a7c66f76709ca2177b39159fc08593aaa83724b159abb93e535aef53d7d6066a317f92d42d17888534fee9daf844260de901c3b18b49ccb2a5f81f0f4639f2e2cfa1ce1d7c791cef6f485d10df989aac02b1e9afd1094603f5307133f5f59ce105a5910700f98fea5a5fcf8f5cf4c797bd79d440cc4f9161f5cc61e0e8f06592050cd1f0f0fd066bd1d6335710fdf8159b75281ee1082bff1da2fc0b631bd346ac"),  # public-check: allow (public test vector)
            ],
            "certInfo": bytes.fromhex("ff54434780170022000b68cec627cc6411099a1f809fde4379f649aa170c7072d1adf230de439efc80810014f7c8b0cdeb31328648130a19733d6fff16e76e1300000003ef605603446ed8c56aa7608d01a6ea5651ee67a8a20022000bdf681917e18529c61e1b85a1e7952f3201eb59c609ed5d8e217e5de76b228bbd0022000b0a10d216b0c3ab82bfdc1f0a016ab9493384c7aee1937ee8800f76b30c9b71a7"),  # public-check: allow (public test vector)
            "pubArea": bytes.fromhex("0001000b0006047200209dffcbf36c383ae699fb9868dc6dcb89d7153884be2803922c124158bfad22ae001000100800000000000100c706586c7f46cdffede0ee0c5ebc8b7a08b36555c8091669e9ef2cb4fd858134a01e9522d3ef924069aeeec2271823fe9879b5079eb3123be2eb39a7e954f8b83b5ebefefda25aed01bd19eab6db1962a3713985b7a2dd1aa7770b5c1567fb0d18521e14abebbccc16832ef10bb05dcc818bbb70c91c224475928ada6f6181ed64f1cfb40db5e01687454cfacafa8318bdc6a677550baa6e24f8af864fa5324e9d930a97cdeb1995b476f21a017b33ab7fe4139f2524c784fcb04cf5241c89f0c145eb23da914ad1722d47a843692a0b2a567d94dd808c13678a51c5a0583dc042dcbba1b9ceff12b159d0539248b0994ee18128ed50dd7a855e54d2459db005"),  # public-check: allow (public test vector)
        },
        "auth_data": bytes.fromhex("54ce651ed715b4aaa755eecebd4ea0950815b334bd07d109893e963018cddbd9450000000008987058cadc4b81b6e130de50dcbe9600206053b7b599d16fb3fb11ea17a344850ebd0d18183a5b7ca6dfbd20c63cdb462aa401030339010020590100c706586c7f46cdffede0ee0c5ebc8b7a08b36555c8091669e9ef2cb4fd858134a01e9522d3ef924069aeeec2271823fe9879b5079eb3123be2eb39a7e954f8b83b5ebefefda25aed01bd19eab6db1962a3713985b7a2dd1aa7770b5c1567fb0d18521e14abebbccc16832ef10bb05dcc818bbb70c91c224475928ada6f6181ed64f1cfb40db5e01687454cfacafa8318bdc6a677550baa6e24f8af864fa5324e9d930a97cdeb1995b476f21a017b33ab7fe4139f2524c784fcb04cf5241c89f0c145eb23da914ad1722d47a843692a0b2a567d94dd808c13678a51c5a0583dc042dcbba1b9ceff12b159d0539248b0994ee18128ed50dd7a855e54d2459db0052143010001"),  # public-check: allow (public test vector)
        "client_data_hash": bytes.fromhex("057a0ecbe7e3e99e8926941614f6af078c802b110be89eb221d69be2e17a1ba4"),  # public-check: allow (public test vector)
    },
    "packed": {
        "statement": {
            "alg": -7,
            "sig": bytes.fromhex("304502200d15daf337d727ab4719b4027114a2ac43cd565d394ced62c3d9d1d90825f0b3022100989615e7394c87f4ad91f8fdae86f7a3326df332b3633db088aac76bffb9a46b"),  # public-check: allow (public test vector)
            "x5c": [
                bytes.fromhex("308202b73082019fa00302010202041d31330d300d06092a864886f70d01010b0500302a3128302606035504030c1f59756269636f2050726576696577204649444f204174746573746174696f6e301e170d3138303332383036333932345a170d3139303332383036333932345a306e310b300906035504061302534531123010060355040a0c0959756269636f20414231223020060355040b0c1941757468656e74696361746f72204174746573746174696f6e3127302506035504030c1e59756269636f205532462045452053657269616c203438393736333539373059301306072a8648ce3d020106082a8648ce3d030107034200047d71e8367cafd0ea6cf0d61e4c6a416ba5bb6d8fad52db2389ad07969f0f463bfdddddc29d39d3199163ee49575a3336c04b3309d607f6160c81e023373e0197a36c306a302206092b0601040182c40a020415312e332e362e312e342e312e34313438322e312e323013060b2b0601040182e51c0201010404030204303021060b2b0601040182e51c01010404120410f8a011f38c0a4d15800617111f9edc7d300c0603551d130101ff04023000300d06092a864886f70d01010b050003820101009b904ceadbe1f1985486fead02baeaa77e5ab4e6e52b7e6a2666a4dc06e241578169193b63dadec5b2b78605a128b2e03f7fe2a98eaeb4219f52220995f400ce15d630cf0598ba662d7162459f1ad1fc623067376d4e4091be65ac1a33d8561b9996c0529ec1816d1710786384d5e8783aa1f7474cb99fe8f5a63a79ff454380361c299d67cb5cc7c79f0d8c09f8849b0500f6d625408c77cbbc26ddee11cb581beb7947137ad4f05aaf38bd98da10042ddcac277604a395a5b3eaa88a5c8bb27ab59c8127d59d6bbba5f11506bf7b75fda7561a0837c46f025fd54dcf1014fc8d17c859507ac57d4b1dea99485df0ba8f34d00103c3eef2ef3bbfec7a6613de"),  # public-check: allow (public test vector)
            ],
        },
        "auth_data": bytes.fromhex("0021f5fc0b85cd22e60623bcd7d1ca48948909249b4776eb515154e57b66ae124100000003f8a011f38c0a4d15800617111f9edc7d004060a386206a3aacecbdbb22d601853d955fdc5d11adfbd1aa6a950d966b348c7663d40173714a9f987df6461beadfb9cd6419ffdfe4d4cf2eec1aa605a4f59bdaa50102032620012158200edb27580389494d74d2373b8f8c2e8b76fa135946d4f30d0e187e120b423349225820e03400d189e85a55de9ab0f538ed60736eb750f5f0306a80060fe1b13010560d"),  # public-check: allow (public test vector)
        "client_data_hash": bytes.fromhex("985b6187d042fb1258892ed637cec88617ddf5f6632351a545617aa2b75261bf"),  # public-check: allow (public test vector)
    },
    "apple": {
        "statement": {
            "alg": -7,
            "x5c": [
                bytes.fromhex("30820242308201c9a00302010202060176af5359ff300a06082a8648ce3d0403023048311c301a06035504030c134170706c6520576562417574686e204341203131133011060355040a0c0a4170706c6520496e632e3113301106035504080c0a43616c69666f726e6961301e170d3230313232383136323732345a170d3230313233313136323732345a3081913149304706035504030c4038303966626331313065613835663233613862323435616563363136333530663337646665393632313232373336653431663862646365663334366138306439311a3018060355040b0c114141412043657274696669636174696f6e31133011060355040a0c0a4170706c6520496e632e3113301106035504080c0a43616c69666f726e69613059301306072a8648ce3d020106082a8648ce3d030107034200041f46a2f159fde354598cdd47e005f1b6e7c9f00ed2a941ec7a88d222f5bcf55d6b078bc5b0be9552d85a974921f5bb848e2bbc3aecd6f71a386d2c87d6eafd37a3553053300c0603551d130101ff04023000300e0603551d0f0101ff0404030204f0303306092a864886f76364080204263024a1220420e56fb6212b3aae885294464fb10184b7fea62c48a6d78e61194e07ae6dacc132300a06082a8648ce3d040302036700306402301de8f0f238eee4f5ae80c59290b51e8c3f79397bf198e444ba162d4fccaab8558b072cf00a7c662f9058ff2a98af61ae0230149403b9643066e73a98d3659563dc4da49bf84e82b2b5bbeaf57755646fa243f36344d44b80a5798203bca023e030c7"),  # public-check: allow (public test vector)
                bytes.fromhex("30820234308201baa003020102021056255395c7a7fb40ebe228d8260853b6300a06082a8648ce3d040303304b311f301d06035504030c164170706c6520576562417574686e20526f6f7420434131133011060355040a0c0a4170706c6520496e632e3113301106035504080c0a43616c69666f726e6961301e170d3230303331383138333830315a170d3330303331333030303030305a3048311c301a06035504030c134170706c6520576562417574686e204341203131133011060355040a0c0a4170706c6520496e632e3113301106035504080c0a43616c69666f726e69613076301006072a8648ce3d020106052b8104002203620004832e872f261491810225b9f5fcd6bb6378b5f55f3fcb045bc735993475fd549044df9bfe19211765c69a1dda050b38d45083401a434fb24d112d56c3e1cfbfcb9891fec0696081bef96cbc77c88dddaf46a5aee1dd515b5afaab93be9c0b2691a366306430120603551d130101ff040830060101ff020100301f0603551d2304183016801426d764d9c578c25a67d1a7de6b12d01b63f1c6d7301d0603551d0e04160414ebae82c4ffa1ac5b51d4cf24610500be63bd7788300e0603551d0f0101ff040403020106300a06082a8648ce3d0403030368003065023100dd8b1a3481a5fad9dbb4e7657b841e144c27b75b876a4186c2b1475750337227efe554457ef648950c632e5c483e70c102302c8a6044dc201fcfe59bc34d2930c1487851d960ed6a75f1eb4acabe38cd25b897d0c805bef0c7f78b07a571c6e80e07"),  # public-check: allow (public test vector)
            ],
        },
        "auth_data": bytes.fromhex("c46cef82ad1b546477591d008b08759ec3e6d2ecb4f39474bfea6969925d03b7450000000000000000000000000000000000000000001473d9429f4052d84debd035eb5bb7e716e3b81863a50102032620012158201f46a2f159fde354598cdd47e005f1b6e7c9f00ed2a941ec7a88d222f5bcf55d2258206b078bc5b0be9552d85a974921f5bb848e2bbc3aecd6f71a386d2c87d6eafd37"),  # public-check: allow (public test vector)
        "client_data_hash": bytes.fromhex("0d3ce80fabbc3adb9dd891deabb8db84603ea1fe2da8b5d4b46d6591aab342f3"),  # public-check: allow (public test vector)
    },
    "android-safetynet": {
        "statement": {
            "ver": '14574037',
            "response": bytes.fromhex("65794a68624763694f694a53557a49314e694973496e67315979493657794a4e53556c476132704451304a496357644264306c435157644a55564a59636d394f4d4670505a464a72516b46425155464251564231626e7042546b4a6e6133466f61326c484f586377516b465263305a4252454a445456467a64304e5257555257555646485258644b566c56365257564e516e64485154465652554e6f54565a534d6a6c32576a4a3462456c47556e6c6b5745347753555a4f62474e75576e425a4d6c5a3654564a4e6430565257555257555646455258647753465a47545764524d45566e54565534654531434e46684556455530545652426545314551544e4e56477377546c5a76574552555254564e56454633543152424d303155617a424f566d3933596b524654453142613064424d565646516d684e51315a5754586846656b4653516d644f566b4a425a3152446130356f596b64736257497a536e566856305634526d704256554a6e546c5a4351574e5552465578646d52584e54425a5632783153555a616346705959336846656b4653516d644f566b4a426231524461325232596a4a6b63317054516b31555255313452337042576b4a6e546c5a4351553155525731474d475248566e706b517a566f596d3153655749796247744d62553532596c5244513046545358644555566c4b53323961535768325930354255555643516c46425247646e5256424252454e44515646765132646e52554a42546d705961336f775a5573785530553062537376527a5633543238725745645452554e79635752754f44687a513342534e325a7a4d54526d537a425361444e6151316c6154455a4963554a724e6b4674576c5a334d6b7335526b6377547a6c79556c426c5555524a566c4a3552544d7755585675557a6c315a3068444e47566e4f573932646b39744b31466b576a4a774f544e5961487031626c46466146565857454e345155524a5255644b537a4e544d6d46425a6e706c4f546c5154464d794f57684d5931463157566849524746444e3039616355357562334e70543064705a6e4d34646a467161545a494c33686f62485244576d557962456f724e3064316448706c6545747765485a7752533930576c4e6d596c6b354d4456785532784361446c6d63476f774d54566a616d3552526d7456633046566432314c566b465664575656656a523053324e47537a52775a585a4f54474634525546734b3039726157784e64456c5a5247466a524456755a5777306545707065584d304d544e6f59576478567a425861476731526c417a4f576848617a6c464c304a3355565271595870546545646b646c677762545a34526c6c6f61433879566b3135576d70554e457436554570465130463352554642595539445157786e6432646e536c564e51545248515446565a45523352554976643146465158644a526d3945515652435a30355753464e5652555245515574435a326479516d6446526b4a52593052425645464e516d644f566b685354554a425a6a684651577042515531434d4564424d56566b5247645256304a4355584643555864485632394b516d45786231524c63585677627a52584e6e68554e6d6f795245466d516d644f566b685454555648524546585a304a545754426d6148564654335a51625374345a323534615646484e6b52795a6c46754f557436516d74435a326479516d6446526b4a5259304a4255564a5a54555a5a6430703357556c4c64316c43516c465653453142523064484d6d67775a4568424e6b78354f585a5a4d30353354473543636d46544e5735694d6a6c7554444a6b4d474e36526e5a4e56454679516d646e636b4a6e52555a4355574e335157395a5a6d4649556a426a5247393254444e43636d46544e5735694d6a6c7554444a6b656d4e7153585a534d564a555456553465457874546e6c6b5245466b516d644f566b685352555647616b46565a32684b61475249556d786a4d3146315756633161324e744f584261517a5671596a497764306c5257555257556a426e516b4a766430644551556c435a3170755a314633516b466e5358644551566c4c5333645a516b4a425346646c55556c4751587042646b4a6e546c5a49556a684653305242625531445532644a6355466e6147673162325249556e64506154683257544e4b63307875516e4a68557a5675596a4935626b77775a465656656b5a5154564d31616d4e746433646e5a305646516d6476636b4a6e525556425a466f315157645251304a4a53444643535568355156424251575233513274315557315264454a6f57555a4a5a5464464e6b784e576a4e425331424556316c43554774694d7a6471616d51344d45393551544e6a5255464251554658576d52454d31424d5155464252554633516b6c4e52566c4453564644553170445632564d536e5a7a61565a584e6b4e6e4b3264714c7a6c335756524b556e70314e456870635755305a566b3059793974655870715a306c6f51557854596d6b76564768365933707864476c714d3252724d335a6954474e4a567a4e4d62444a434d4738334e5564525a47684e61576469516d644253465642566d6852523231704c316833645870554f5756484f564a4d535374344d466f7964574a35576b5657656b45334e564e5a566d5268536a424f4d45464251555a7457464535656a56425155464351553142556d704352554670516d4e4464304535616a644f56456459554449334f486f306148497664554e496155464754486c7651334579537a41726555785364307056596d644a5a3259345a306871646e42334d6d31434d555654616e45795432597a5154424252554633513274755132464653305a5665566f335a69395264456c335246465a536b7476576b6c6f646d4e4f5156464654454a525155526e5a30564351556b35626c526d556b744a56326430624664734d33644354445531525652574e6d7468656e4e77614663786555466a4e55523162545a59547a51786131703664306f324d58644b62575253556c517656584e4453586b78533056304d6d4d775257706e6247354b513059795a574633593056586245785257544a5955457835526d70725631464f596c4e6f516a46704e466379546c4a48656c426f64444e744d5749304f57686963335231574530326446673151336c465347355561446843623230304c316473526d6c6f656d686e626a67785247786b623264364c3073795658644e4e6c4d32513049765530563461326c575a6e5972656d4a4b4d484a71646d63354e4546735a4770565a6c563361306b35566b354e616b56514e575534655752434d32394d62445a6e624842445a5559315a47646d5531673056546c344d7a56766169394a5357517a565555765a464277596939785a3064326332746d5a475636644731566447557653314e74636d6c33593264565631646c57475a55596b6b7a656e4e7061336461596d747762564a5a533231715547316f646a527962476c3652304e4864446851626a68776354684e4d6b74455a6939514d3274576233517a5a544534555430694c434a4e53556c4655327044513046365332644264306c435157644a546b466c547a42746355644f61584674516b7058624646315245464f516d64726357687261556335647a42435156467a526b4645516b314e553046335347645a52465a525555784665475249596b633561566c58654652685632523153555a4b646d497a555764524d45566e54464e43553031715256524e516b56485154465652554e6f545574534d6e6832575731476331557962473569616b565554554a4652304578565556426545314c556a4a34646c6c74526e4e564d6d7875596d70425a555a334d48684f656b457954565256643031455158644f52457068526e63776555315552586c4e564656335455524264303545536d464e52556c3451337042536b4a6e546c5a4351566c5551577857564531534e48644951566c45566c465253305634566b68694d6a6c75596b64565a315a49536a466a4d31466e56544a5765575274624770615745313452587042556b4a6e546c5a43515531555132746b56565635516b525255304634564870466432646e52576c4e5154424851314e7852314e4a596a4e4555555643515646565155453053554a45643046335a3264465330467653554a425555525252303035526a464a646b34774e587072555538354b33524f4d58424a556e5a4b656e703554315249567a5645656b5661614551795a564244626e5a5651544252617a4934526d644a51325a4c63554d355257747a517a52554d6d5a58516c6c724c3270445a6b4d7a556a4e57576b316b5579396b546a526153304e4655467053636b463652484e7053315645656c4a7962554a43536a56336457526e656d356b5355315a5930786c4c314a4852305a734e586c5052456c4c5a32704664693954536b6776565577725a4556686248524f4d54464362584e4c4b325652625531474b79744259336848546d68794e546c7854533835615777334d556b795a453434526b646d5932526b643356685a576f30596c686f6344424d59314643596d703454574e4a4e3070514d47464e4d31513053537445633246346255744763324a71656d4655546b4d3564587077526d786e54306c6e4e334a534d6a563462336c75565868324f485a4f625774784e33706b554564495747743456316b33623063356169744b61314a35516b4643617a6459636b706d6233566a516c704663555a4b536c4e51617a64595154424d5331637757544e364e5739364d6b5177597a4630536b74335345466e54554a42515564715a326446656b314a53554a4d656b4650516d644f566b68524f454a425a6a6846516b464e5130465a5758644955566c45566c497762454a435758644751566c4a5333645a516b4a52565568426430564851304e7a5230465256555a436430314454554a4a5230457856575246643056434c3364525355314257554a425a6a6844515646426430685257555257556a4250516b4a5a52555a4b616c4972527a52524e6a6772596a644851325a48536b4669623039304f554e6d4d484a4e516a6848515446565a456c3355566c4e516d4642526b7032615549785a473549516a6442595764695a5664695532464d5a43396a52316c5a645531455655644451334e4851564656526b4a3352554a4351327433536e704262454a6e5a334a435a305647516c466a6430465a575670685346497759305276646b77794f57706a4d30463159306430634578745a485a694d6d4e32576a4e4f6555317151586c435a30355753464934525574365158424e5132566e536d4642616d6870526d396b53464a3354326b34646c6b7a536e4e4d626b4a7959564d31626d49794f57354d4d6d52365932704a646c6f7a546e6c4e61545671593231336431423357555257556a426e516b526e64303571515442435a3170755a314633516b466e5358644c616b4676516d646e636b4a6e52555a4355574e4451564a5a59324649556a426a5345303254486b3564324579613356614d6a6c32576e6b3565567059516e5a6a4d6d7777596a4e4b4e557836515535435a32747861477470527a6c334d454a4255584e4751554650513046525255464862304572546d35754e7a68354e6e4253616d513557477852563035684e3068555a326c614c33497a556b35486132315662566c49554646784e6c4e6a64476b3555455668616e5a33556c517961566455534646794d444a6d5a584e785433464357544a46564656335a3170524b3278736447394f526e5a6f6330383564485a435130394a5958707763336458517a6c68536a6c34616e55306446644555556734546c5a564e6c6c615769395964475645553064564f566c36536e4651616c6b3463544e4e52486879656d31785a58424351325931627a687464793933536a52684d6b633265487056636a5a47596a5a554f45316a524538794d6c424d556b773264544e4e4e465236637a4e424d6b3078616a5a696557744b57576b346431644a556d5242646b744d563170314c324634516c5a69656c6c746357313361323031656b785452466331626b6c42536d4a4654454e5251317033545567314e6e517952485a7862325a34637a5a43516d4e44526b6c6156564e776548553265445a305a4442574e314e32536b4e4462334e70636c4e7453574630616938355a464e54566b525261574a6c644468784c7a6456537a52324e467056546a677759585275576e6f786557633950534a6466512e65794a756232356a5a534936496e70694e5645354e4656506148464f576e525655574572615759304e6e4631554452775a575a514e324a6e51575270513368726144465a524773394969776964476c745a584e305957317754584d694f6a45314e444d304f4449314e6a67344e546773496d467761314268593274685a32564f5957316c496a6f69593239744c6d6476623264735a533568626d527962326c6b4c6d647463794973496d4677613052705a32567a64464e6f595449314e694936496e4978597a5a69546b4a6d5130686a5a4863765a57704b5345314e576a686f616b497255307858613142534d306c7265545a6a563164684e453039496977695933527a55484a765a6d6c735a55316864474e6f496a7030636e566c4c434a68634774445a584a3061575a70593246305a5552705a32567a64464e6f595449314e694936577949345544467a567a42465545706a633278334e315636556e4e70574577324e486372547a557752575172556b4a4a513352686554466e4d6a524e50534a644c434a6959584e7059306c756447566e636d6c306553493664484a315a58302e4c713957704f4a5f47696c6f637650435462494e324b35467470705857326654517a43573270766231426f35714f5a6e4a306f4f594255714d6778782d7a67686c6c75536b6b494966505476596c327a5a555173592d534e6c4278374a41537144626b734d79527364553972314a6e3844327a4574697046676a6d5a556b6f7a6937416e676e486f4135643059702d4e4636736c6d725f464c4d70414f6e4c5a59396c5245773843786e6d736f335068377a595575374f355378615247776a38654d4b7964594a594861323368324338616375514b6753574c32596c4739542d6f4b5430434a386a4f53724b6e48723339654d6f375046583034363464695576585573765f4d396b52494951714350304c7a696c474d644a565572764655376b673863736e4650364b4d446659373052475a35657933654e71735f44352d706a5066433458507350736b736d795f77662d33554f6d77"),  # public-check: allow (public test vector)
        },
        "auth_data": bytes.fromhex("720c20fde835785e0f5ebcad8ef6a7bd88804a91612a2e820e0059b8d5358797450000000000000000000000000000000000000000004101c8fd9b533d6adacf6710ebcfb39f6361c4d7e8787db47dc0a75ae0e7c862198c9c83b81ef2547bb5669314095fc846af4ecac6875f7b230cac7359c76b0c20f7a5010203262001215820a28851e2d411b5b2c289da50d41cc41be88498941fc256dab500b21c8dafe8d1225820d289dd467715be06a622771a7b21e1bbe2372f8713d20dd7888a6e7ae1845ca8"),  # public-check: allow (public test vector)
        "client_data_hash": bytes.fromhex("8422c80f3428e4e6465f76ebc8a4a93759a0a2e1fb845ee5eea7a02027408520"),  # public-check: allow (public test vector)
    },
}

MS_TPM_ROOT = bytes.fromhex("308205f5308203dda00302010202105db6304e0cbf27bf49b8c869501e5dcb300d06092a864886f70d01010b050030818c310b3009060355040613025553311330110603550408130a57617368696e67746f6e3110300e060355040713075265646d6f6e64311e301c060355040a13154d6963726f736f667420436f72706f726174696f6e313630340603550403132d4d6963726f736f66742054504d20526f6f7420436572746966696361746520417574686f726974792032303134301e170d3134313231303231333131395a170d3339313231303231333932385a30818c310b3009060355040613025553311330110603550408130a57617368696e67746f6e3110300e060355040713075265646d6f6e64311e301c060355040a13154d6963726f736f667420436f72706f726174696f6e313630340603550403132d4d6963726f736f66742054504d20526f6f7420436572746966696361746520417574686f72697479203230313430820222300d06092a864886f70d01010105000382020f003082020a02820201009fa7f9b9cab7f2472110bfa08ff182482c61d3f33f4829bddb8303619b46db61f8be16532a19286070eeecf96e38cff00aa5e18131ca34771194382ea9d90a1329a02a1f6de0d1e0c8c21354c6c168211a94b498cdc6b560fd5e2304e2b1362b4556de974dd022f39186ef65bb36c104c57c4eb6c8d4220e3c87156019e01407e1e59af30ac3314c480277940a953acc2c0cfa5e90878a215f4eb7047cd79534937357c3b223da2ae30c8d68caf6fa7950714f6be74c016afa3a58d064f148837699e1c51fcd2f72fa7efb1ecd4d5cf067e84e036faefdcf80d38485f2a0a7994efd5a69639697f7b1b032c6b76993313cb291557cb83d5e46362b885a66a110f024a00430e7da5116abce9ee191af53384946c83da0395e05b1caf63310180b2c0b98e2f30385434982ee28084f4a9ef26b0113df402f6351d17ccc01c5eb52a963f6fb26513582651e9a2be504ee44383347e65e8fe696c7aad6358c78de42ed868cde549dd00ac0f988423f3999665a7e5661fecef0b07fd40eec72b62fe38143f1c93767e8715e9924940b2324cb0765af6606a87e551d4089c5f8b991bc9b5eb1eb9654dae52905adeb9fc093366c35ed91ce8ae49626d4bdf8fad9540f258e07f842003583a34f38488b1b67e7f069beaf9024fbdb6abfbd8a0ddd853c127b5f1e2cb588ff5a334fb445215b8adc2cade4b4b7dccba79aed1a1cc39cb90203010001a351304f300b0603551d0f040403020186300f0603551d130101ff040530030101ff301d0603551d0e041604147a8c0ace2f486217e294d1ae55c152ec7174a456301006092b06010401823715010403020100300d06092a864886f70d01010b050003820201005b88a8a35f89f55582d149ed4815dc5d19b578f4d56a6b6cc55cbf1a93f812625ddd46f9dc9ccd05f61d81f50be750a9a52dd963a0686a007e0eaa00d866d22feeec1461c197991ae8535e96bc2c1fa555c38c55ffc9252239aa3b27dab4f62ccf4b147597affab79e886a4a5685eb2ba0439d4536eff9a03ed7a6e58296bc707fb28a1f52b2cacd957759f19dc7dcc1afc574c56eaf3b708a6aa92a53dcba12c430df89fb78909b115550f1574577d895d69997c1a0407c1c24be23d32843fd0a6fb36c520e2ebdd5dc22fd8498fe8244d4b975a5249eb0557106e62e2b21b2c0579f54ad6e0ba273feb1eaaf58c258505c6efe7885d11ddf48633e354d750ed055921459b75bb4905859aa30f3d5d5b27d3fcdec791edd6b03a9416c062fbc484c3dd2b5b1d9a5242ef2a8f37a14e0cc789dafb623797d1766b654d1a4e0aee5ddad34839d6688f8aad036b48eac37d0f68b96e4cc4c6639f919d9561e74243ea793e11adf046453c6a26059e92317ca059ef6c2199861afde823f4829eaa9474bee2de6db5347c905ff3cd0ad63583dd9e52172257a34e7b32fd0e3f0e66b6dcad139f39648cb926c6915e5b0ea161915c4de4513fcc291d54a00811e7873c06c87ef43ab6c2a20af66467d79cef0437b21c6ebe733bab2e8a7388e51e5a893164dd6ccab11d2a5845a0f61abe6eadf8fcc87297716701c0f95de32c93df2")  # public-check: allow (public test vector)
WINDOWS_HELLO_AAGUID = "08987058-cadc-4b81-b6e1-30de50dcbe96"
