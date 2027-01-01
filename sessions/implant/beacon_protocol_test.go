package main

import (
	"bytes"
	"fmt"
	"testing"
)

func TestBeaconRatchetMirrorsPython(t *testing.T) {
	client, err := NewBeaconHybridClient()
	if err != nil {
		t.Fatal(err)
	}
	hello, err := client.Hello()
	if err != nil {
		t.Fatal(err)
	}
	var responder BeaconHybridResponder
	reply, serverKeys, err := responder.Respond(hello)
	if err != nil {
		t.Fatal(err)
	}
	clientKeys, err := client.Finish(reply)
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
	if got := fmt.Sprintf("%x", blob); got != "00000000000000000000000060258634a3f5ce32baf72382867fa8de151ea6d0c32920c84aa004d83eef" {
		t.Fatalf("ratchet wire parity mismatch: %s", got)
	}
	plain, err := receiver.Open(epoch, counter, blob, nil)
	if err != nil || !bytes.Equal(plain, []byte("beacon tasking")) {
		t.Fatalf("fixed vector open failed: %v %q", err, plain)
	}
}

func seqBytes(start, end int) []byte {
	out := make([]byte, end-start)
	for i := range out {
		out[i] = byte(start + i)
	}
	return out
}
