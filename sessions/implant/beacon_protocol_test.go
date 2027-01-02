package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"testing"
)

func TestBeaconServerAuthFailsClosed(t *testing.T) {
	identity, err := GenerateBeaconServerIdentity()
	if err != nil {
		t.Fatal(err)
	}
	pin := identity.PublicBytes()
	var responder BeaconHybridResponder

	client, err := NewBeaconHybridClient(pin)
	if err != nil {
		t.Fatal(err)
	}
	hello, err := client.Hello()
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := responder.Respond(hello); err == nil {
		t.Fatal("responder accepted missing identity")
	}
	reply, _, err := responder.Respond(hello, identity)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := client.Finish(reply); err != nil {
		t.Fatalf("valid handshake failed: %v", err)
	}

	noPin, _ := NewBeaconHybridClient()
	noPinHello, _ := noPin.Hello()
	noPinReply, _, err := responder.Respond(noPinHello, identity)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := noPin.Finish(noPinReply); err == nil {
		t.Fatal("finish without pinned key accepted")
	}

	wrongIdentity, _ := GenerateBeaconServerIdentity()
	wrongPinClient, _ := NewBeaconHybridClient(pin)
	wrongPinHello, _ := wrongPinClient.Hello()
	wrongPinReply, _, err := responder.Respond(wrongPinHello, identity)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := wrongPinClient.Finish(wrongPinReply, wrongIdentity.PublicBytes()); err == nil {
		t.Fatal("finish with wrong pinned key accepted")
	}

	mitmClient, _ := NewBeaconHybridClient(pin)
	mitmHello, _ := mitmClient.Hello()
	mitmReply, _, err := responder.Respond(mitmHello, wrongIdentity)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := mitmClient.Finish(mitmReply); err == nil {
		t.Fatal("MITM reply without pinned identity accepted")
	}

	missingClient, _ := NewBeaconHybridClient(pin)
	missingHello, _ := missingClient.Hello()
	missingReply, _, err := responder.Respond(missingHello, identity)
	if err != nil {
		t.Fatal(err)
	}
	var asMap map[string]any
	if err := json.Unmarshal(missingReply, &asMap); err != nil {
		t.Fatal(err)
	}
	delete(asMap, "auth")
	missingPayload, _ := json.Marshal(asMap)
	if _, err := missingClient.Finish(missingPayload); err == nil {
		t.Fatal("reply without auth accepted")
	}

	tamperedClient, _ := NewBeaconHybridClient(pin)
	tamperedHello, _ := tamperedClient.Hello()
	tamperedReply, _, err := responder.Respond(tamperedHello, identity)
	if err != nil {
		t.Fatal(err)
	}
	asMap = nil
	if err := json.Unmarshal(tamperedReply, &asMap); err != nil {
		t.Fatal(err)
	}
	auth, err := base64.StdEncoding.DecodeString(asMap["auth"].(string))
	if err != nil {
		t.Fatal(err)
	}
	auth[0] ^= 1
	asMap["auth"] = base64.StdEncoding.EncodeToString(auth)
	tamperedPayload, _ := json.Marshal(asMap)
	if _, err := tamperedClient.Finish(tamperedPayload); err == nil {
		t.Fatal("reply with tampered auth accepted")
	}

	lowClient, _ := NewBeaconHybridClient(pin)
	lowHello, _ := lowClient.Hello()
	lowReply, _, err := responder.Respond(lowHello, identity)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(lowReply, &asMap); err != nil {
		t.Fatal(err)
	}
	asMap["x25519"] = base64.StdEncoding.EncodeToString(make([]byte, 32))
	lowPayload, _ := json.Marshal(asMap)
	if _, err := lowClient.Finish(lowPayload); err == nil {
		t.Fatal("low-order server X25519 accepted")
	}
}

func TestBeaconRatchetMirrorsPython(t *testing.T) {
	identity, err := GenerateBeaconServerIdentity()
	if err != nil {
		t.Fatal(err)
	}
	client, err := NewBeaconHybridClient(identity.PublicBytes())
	if err != nil {
		t.Fatal(err)
	}
	hello, err := client.Hello()
	if err != nil {
		t.Fatal(err)
	}
	var responder BeaconHybridResponder
	reply, serverKeys, err := responder.Respond(hello, identity)
	if err != nil {
		t.Fatal(err)
	}
	clientKeys, err := client.Finish(reply, identity.PublicBytes())
	if err != nil {
		t.Fatal(err)
	}
	sender, err := NewBeaconRatchetForSession(clientKeys, "initiator")
	if err != nil {
		t.Fatal(err)
	}
	receiver, err := NewBeaconRatchetForSession(serverKeys, "responder")
	if err != nil {
		t.Fatal(err)
	}
	epoch, counter, blob, err := sender.Seal([]byte("beacon tasking"), []byte("aad"))
	if err != nil {
		t.Fatal(err)
	}
	if epoch != 0 || counter != 0 {
		t.Fatalf("unexpected ratchet coordinates: %d/%d", epoch, counter)
	}
	plain, err := receiver.Open(epoch, counter, blob, []byte("aad"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(plain, []byte("beacon tasking")) {
		t.Fatalf("plaintext mismatch: %q", plain)
	}
	if _, err := receiver.Open(epoch, counter, blob, []byte("aad")); err == nil {
		t.Fatal("replayed ratchet message accepted")
	}
	_, secondCounter, secondBlob, err := sender.Seal([]byte("second"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if secondCounter != 1 {
		t.Fatalf("counter did not advance: %d", secondCounter)
	}
	if _, err := receiver.Open(epoch, secondCounter, secondBlob, nil); err != nil {
		t.Fatal(err)
	}
	if err := sender.Advance(); err != nil {
		t.Fatal(err)
	}
	if err := receiver.Advance(); err != nil {
		t.Fatal(err)
	}
	nextEpoch, _, nextBlob, err := sender.Seal([]byte("epoch1"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if nextEpoch != 1 {
		t.Fatalf("epoch did not advance: %d", nextEpoch)
	}
	if _, err := receiver.Open(nextEpoch, 0, nextBlob, nil); err != nil {
		t.Fatal(err)
	}
}

func TestBeaconRatchetFailedOpenLeavesStateIntact(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver, _ := NewBeaconRatchetForSession(keys, "responder")
	epoch, counter, blob, err := sender.Seal([]byte("tasking"), []byte("aad"))
	if err != nil {
		t.Fatal(err)
	}
	tampered := append([]byte{}, blob...)
	tampered[len(tampered)-1] ^= 1
	if _, err := receiver.Open(epoch, counter, tampered, []byte("aad")); err == nil {
		t.Fatal("tampered ratchet message accepted")
	}
	if receiver.recvCounter != 0 || receiver.epoch != 0 {
		t.Fatalf("failed open mutated receiver state: epoch=%d recv=%d", receiver.epoch, receiver.recvCounter)
	}
	if _, err := receiver.Open(epoch, counter, blob, []byte("wrong")); err == nil {
		t.Fatal("message with wrong AAD accepted")
	}
	if receiver.recvCounter != 0 {
		t.Fatal("failed AAD check mutated receiver state")
	}
	plain, err := receiver.Open(epoch, counter, blob, []byte("aad"))
	if err != nil || !bytes.Equal(plain, []byte("tasking")) {
		t.Fatalf("valid open after failed open failed: %v %q", err, plain)
	}
}

func TestBeaconRatchetNonceAndEpochRules(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver, _ := NewBeaconRatchetForSession(keys, "responder")
	epoch, counter, blob, err := sender.Seal([]byte("tasking"), nil)
	if err != nil {
		t.Fatal(err)
	}
	badNonce := append([]byte{}, blob...)
	badNonce[11] ^= 1
	if _, err := receiver.Open(epoch, counter, badNonce, nil); err == nil {
		t.Fatal("nonce/counter mismatch accepted")
	}
	if receiver.recvCounter != 0 {
		t.Fatal("nonce mismatch mutated receiver state")
	}
	if _, err := receiver.Open(epoch, counter, blob, nil); err != nil {
		t.Fatal(err)
	}

	sender2, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver2, _ := NewBeaconRatchetForSession(keys, "responder")
	oldEpoch, oldCounter, oldBlob, _ := sender2.Seal([]byte("old"), nil)
	if err := sender2.Advance(); err != nil {
		t.Fatal(err)
	}
	nextEpoch, _, nextBlob, err := sender2.Seal([]byte("new"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if nextEpoch != 1 {
		t.Fatalf("expected epoch 1, got %d", nextEpoch)
	}
	if _, err := receiver2.Open(nextEpoch+1, 0, nextBlob, nil); err == nil {
		t.Fatal("epoch+2 accepted")
	}
	if _, err := receiver2.Open(nextEpoch, 0, nextBlob, nil); err != nil {
		t.Fatal(err)
	}
	if receiver2.epoch != 1 {
		t.Fatalf("receiver did not advance: %d", receiver2.epoch)
	}
	if _, err := receiver2.Open(oldEpoch, oldCounter, oldBlob, nil); err == nil {
		t.Fatal("old epoch frame accepted after advance")
	}
}

func TestBeaconRatchetCounterReservedBeforeSend(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver, _ := NewBeaconRatchetForSession(keys, "responder")
	_, firstCounter, _, err := sender.Seal([]byte("lost-report"), nil)
	if err != nil || firstCounter != 0 {
		t.Fatalf("first seal failed: %v %d", err, firstCounter)
	}
	epoch, secondCounter, secondBlob, err := sender.Seal([]byte("different-report"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if secondCounter != 1 {
		t.Fatalf("counter reused after failed send: %d", secondCounter)
	}
	plain, err := receiver.Open(epoch, secondCounter, secondBlob, nil)
	if err != nil || !bytes.Equal(plain, []byte("different-report")) {
		t.Fatalf("second report did not open: %v %q", err, plain)
	}
}

func TestBeaconRatchetSkippedFIFO(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver, _ := NewBeaconRatchetForSession(keys, "responder")
	type frame struct {
		epoch, counter uint64
		blob           []byte
	}
	frames := make([]frame, 67)
	for i := range frames {
		e, c, blob, err := sender.Seal([]byte(fmt.Sprintf("m%d", i)), nil)
		if err != nil {
			t.Fatal(err)
		}
		frames[i] = frame{e, c, blob}
	}
	if _, err := receiver.Open(frames[64].epoch, frames[64].counter, frames[64].blob, nil); err != nil {
		t.Fatal(err)
	}
	if len(receiver.skipped) != ratchetMaxSkipped {
		t.Fatalf("unexpected skipped count: %d", len(receiver.skipped))
	}
	if _, err := receiver.Open(frames[66].epoch, frames[66].counter, frames[66].blob, nil); err != nil {
		t.Fatal(err)
	}
	if len(receiver.skipped) != ratchetMaxSkipped {
		t.Fatalf("skipped window not bounded: %d", len(receiver.skipped))
	}
	if _, err := receiver.Open(frames[0].epoch, frames[0].counter, frames[0].blob, nil); err == nil {
		t.Fatal("oldest evicted skipped key still accepted")
	}
	if _, err := receiver.Open(frames[1].epoch, frames[1].counter, frames[1].blob, nil); err != nil {
		t.Fatal(err)
	}
}

func TestBeaconReplayWindowHighCounterAndRange(t *testing.T) {
	window := NewBeaconReplayWindow(1024)
	if !window.Accepts(maxBeaconCounter) {
		t.Fatal("max counter rejected")
	}
	window.Remember(maxBeaconCounter)
	if window.Accepts(maxBeaconCounter) {
		t.Fatal("max counter replay accepted")
	}
	if window.Accepts(maxBeaconCounter + 1) {
		t.Fatal("out-of-range counter accepted")
	}
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	if _, err := BeaconSealFrame(keys, beaconDirectionB2C, maxBeaconCounter+1, []byte("x"), nil); err == nil {
		t.Fatal("seal accepted out-of-range counter")
	}
}

func TestBeaconRatchetCloseAndOversize(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	session, _ := NewBeaconRatchetForSession(keys, "initiator")
	large := make([]byte, beaconMaxFrameBytes+1)
	if _, _, _, err := session.Seal(large, nil); err == nil {
		t.Fatal("oversize ratchet plaintext accepted")
	}
	session.Close()
	if _, _, _, err := session.Seal([]byte("x"), nil); err == nil {
		t.Fatal("sealed after close")
	}
	if _, err := session.Open(0, 0, make([]byte, 28), nil); err == nil {
		t.Fatal("opened after close")
	}
}

func TestBeaconRatchetWireVectorParity(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, err := NewBeaconRatchetForSession(keys, "initiator")
	if err != nil {
		t.Fatal(err)
	}
	receiver, err := NewBeaconRatchetForSession(keys, "responder")
	if err != nil {
		t.Fatal(err)
	}
	epoch, counter, blob, err := sender.Seal([]byte("beacon tasking"), nil)
	if err != nil {
		t.Fatal(err)
	}
	if epoch != 0 || counter != 0 {
		t.Fatalf("unexpected ratchet coordinates: %d/%d", epoch, counter)
	}
	if got := fmt.Sprintf("%x", blob); got != "00000000000000000000000060258634a3f5ce32baf72382867fc05ca3f62e8070dc4750229074c7e744" {
		t.Fatalf("ratchet wire parity mismatch: %s", got)
	}
	plain, err := receiver.Open(epoch, counter, blob, nil)
	if err != nil || !bytes.Equal(plain, []byte("beacon tasking")) {
		t.Fatalf("fixed vector open failed: %v %q", err, plain)
	}
}

func TestBeaconRatchetFrameWireParity(t *testing.T) {
	keys := &BeaconSessionKeys{
		BeaconToC2:     seqBytes(0, 32),
		C2ToBeacon:     seqBytes(32, 64),
		TranscriptHash: seqBytes(64, 96),
	}
	sender, _ := NewBeaconRatchetForSession(keys, "initiator")
	receiver, _ := NewBeaconRatchetForSession(keys, "responder")
	frame, err := sender.SealFrame(beaconDirectionB2C, []byte("beacon tasking"), nil)
	if err != nil {
		t.Fatal(err)
	}
	header, direction, epoch, counter, blob, err := ParseBeaconRatchetHeader(frame)
	if err != nil {
		t.Fatal(err)
	}
	if string(header[:5]) != ratchetFrameMagic || direction != beaconDirectionB2C || epoch != 0 || counter != 0 {
		t.Fatalf("unexpected frame header: %x %d %d/%d", header, direction, epoch, counter)
	}
	checker, _ := NewBeaconRatchetForSession(keys, "initiator")
	_, _, expectedBlob, err := checker.Seal([]byte("beacon tasking"), header)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(blob, expectedBlob) {
		t.Fatalf("frame blob mismatch: %x", blob)
	}
	plain, err := receiver.OpenFrame(beaconDirectionB2C, frame, nil)
	if err != nil || !bytes.Equal(plain, []byte("beacon tasking")) {
		t.Fatalf("frame open failed: %v %q", err, plain)
	}
}

func seqBytes(start, end int) []byte {
	out := make([]byte, end-start)
	for i := range out {
		out[i] = byte(start + i)
	}
	return out
}
