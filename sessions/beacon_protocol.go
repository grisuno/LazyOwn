//go:build !ignore

package main

// Unified LazyBeacon/2 Go protocol primitives: hybrid X25519 + ML-KEM-768
// handshake, HKDF-SHA256 session keys and AES-256-GCM framed envelopes.
// Mirrors modules/beacon_protocol.py byte-for-byte on the wire.

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/hkdf"
	"crypto/mlkem"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
)

const (
	BeaconProtocolID     = "lazybeacon/2"
	BeaconProtocolKEM    = "X25519+ML-KEM-768"
	beaconProtocolMagic  = "LZB2"
	beaconProtocolVer    = byte(2)
	beaconDirectionB2C   = byte(0)
	beaconDirectionC2B   = byte(1)
	beaconFrameHeaderLen = 14
)

type beaconHandshakeMessage struct {
	Protocol string `json:"protocol"`
	KEM      string `json:"kem"`
	X25519   []byte `json:"x25519"`
	MLKEM768 []byte `json:"mlkem768"`
}

type BeaconSessionKeys struct {
	BeaconToC2     []byte
	C2ToBeacon     []byte
	TranscriptHash []byte
}

type BeaconHybridClient struct {
	xPrivate *ecdh.PrivateKey
	mlkem    *mlkem.DecapsulationKey768
	hello    []byte
	keys     *BeaconSessionKeys
}

type BeaconHybridResponder struct{}

// NewBeaconHybridClient creates the initiator half of a hybrid handshake.
func NewBeaconHybridClient() (*BeaconHybridClient, error) {
	xPriv, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	dk, err := mlkem.GenerateKey768()
	if err != nil {
		return nil, err
	}
	return &BeaconHybridClient{xPrivate: xPriv, mlkem: dk}, nil
}

// Hello returns the encoded client hello message.
func (c *BeaconHybridClient) Hello() ([]byte, error) {
	if c == nil || c.xPrivate == nil || c.mlkem == nil {
		return nil, errors.New("hybrid client is not initialized")
	}
	if len(c.hello) > 0 {
		return c.hello, nil
	}
	msg := beaconHandshakeMessage{
		Protocol: BeaconProtocolID,
		KEM:      BeaconProtocolKEM,
		X25519:   c.xPrivate.PublicKey().Bytes(),
		MLKEM768: c.mlkem.EncapsulationKey().Bytes(),
	}
	raw, err := json.Marshal(msg)
	if err != nil {
		return nil, err
	}
	c.hello = raw
	return raw, nil
}

// Finish consumes the server handshake reply and derives session keys.
func (c *BeaconHybridClient) Finish(reply []byte) (*BeaconSessionKeys, error) {
	if c == nil || c.xPrivate == nil || c.mlkem == nil {
		return nil, errors.New("hybrid client is not initialized")
	}
	if c.keys != nil {
		return nil, errors.New("hybrid handshake already finished")
	}
	var msg beaconHandshakeMessage
	if err := json.Unmarshal(reply, &msg); err != nil {
		return nil, fmt.Errorf("malformed handshake reply: %w", err)
	}
	if msg.Protocol != BeaconProtocolID || msg.KEM != BeaconProtocolKEM {
		return nil, errors.New("handshake reply protocol mismatch")
	}
	serverPub, err := ecdh.X25519().NewPublicKey(msg.X25519)
	if err != nil {
		return nil, err
	}
	sharedX, err := c.xPrivate.ECDH(serverPub)
	if err != nil {
		return nil, err
	}
	sharedM, err := c.mlkem.Decapsulate(msg.MLKEM768)
	if err != nil {
		return nil, err
	}
	hello, err := c.Hello()
	if err != nil {
		return nil, err
	}
	keys, err := deriveBeaconSessionKeys(sharedX, sharedM, hello, reply)
	if err != nil {
		return nil, err
	}
	c.keys = keys
	return keys, nil
}

// Respond performs the server half of one LazyBeacon/2 handshake.
func (r *BeaconHybridResponder) Respond(hello []byte) ([]byte, *BeaconSessionKeys, error) {
	var msg beaconHandshakeMessage
	if err := json.Unmarshal(hello, &msg); err != nil {
		return nil, nil, fmt.Errorf("malformed handshake hello: %w", err)
	}
	if msg.Protocol != BeaconProtocolID || msg.KEM != BeaconProtocolKEM {
		return nil, nil, errors.New("handshake hello protocol mismatch")
	}
	clientPub, err := ecdh.X25519().NewPublicKey(msg.X25519)
	if err != nil {
		return nil, nil, err
	}
	serverPriv, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		return nil, nil, err
	}
	sharedX, err := serverPriv.ECDH(clientPub)
	if err != nil {
		return nil, nil, err
	}
	clientMLKEM, err := mlkem.NewEncapsulationKey768(msg.MLKEM768)
	if err != nil {
		return nil, nil, err
	}
	sharedM, ciphertext := clientMLKEM.Encapsulate()
	replyMsg := beaconHandshakeMessage{
		Protocol: BeaconProtocolID,
		KEM:      BeaconProtocolKEM,
		X25519:   serverPriv.PublicKey().Bytes(),
		MLKEM768: ciphertext,
	}
	reply, err := json.Marshal(replyMsg)
	if err != nil {
		return nil, nil, err
	}
	keys, err := deriveBeaconSessionKeys(sharedX, sharedM, hello, reply)
	if err != nil {
		return nil, nil, err
	}
	return reply, keys, nil
}

func deriveBeaconSessionKeys(sharedX, sharedM, hello, reply []byte) (*BeaconSessionKeys, error) {
	if len(sharedX) != 32 || len(sharedM) != 32 {
		return nil, errors.New("hybrid KEM produced an invalid shared secret length")
	}
	h := sha256.New()
	h.Write([]byte("lazybeacon/2 hello\x00"))
	h.Write(hello)
	h.Write([]byte("\x00lazybeacon/2 reply\x00"))
	h.Write(reply)
	transcriptHash := h.Sum(nil)
	transcript := append(append([]byte{}, hello...), reply...)
	secret := append(append([]byte{}, sharedX...), sharedM...)
	info := append([]byte("lazybeacon/2 session keys\x00"), transcript...)
	material, err := hkdf.Key(sha256.New, secret, transcriptHash, string(info), 64)
	if err != nil {
		return nil, err
	}
	return &BeaconSessionKeys{
		BeaconToC2:     material[:32],
		C2ToBeacon:     material[32:],
		TranscriptHash: transcriptHash,
	}, nil
}

func (k *BeaconSessionKeys) keyFor(direction byte) ([]byte, error) {
	if k == nil {
		return nil, errors.New("session keys are nil")
	}
	switch direction {
	case beaconDirectionB2C:
		return k.BeaconToC2, nil
	case beaconDirectionC2B:
		return k.C2ToBeacon, nil
	default:
		return nil, fmt.Errorf("unknown direction: %d", direction)
	}
}

// BeaconSealFrame encrypts one AES-256-GCM frame with explicit direction,
// monotonic counter and associated data.
func BeaconSealFrame(keys *BeaconSessionKeys, direction byte, counter uint64, plaintext, aad []byte) ([]byte, error) {
	if counter > (1<<63)-1 {
		return nil, fmt.Errorf("counter out of range: %d", counter)
	}
	key, err := keys.keyFor(direction)
	if err != nil {
		return nil, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	header := make([]byte, beaconFrameHeaderLen)
	copy(header[:4], beaconProtocolMagic)
	header[4] = beaconProtocolVer
	header[5] = direction
	binary.BigEndian.PutUint64(header[6:14], counter)
	nonce := make([]byte, 12)
	binary.BigEndian.PutUint64(nonce[4:], counter)
	sealed := gcm.Seal(nil, nonce, plaintext, append(append([]byte{}, header...), aad...))
	return append(header, sealed...), nil
}

// BeaconReplayWindow tracks authenticated counters for one direction.
type BeaconReplayWindow struct {
	Size    uint64
	Highest int64
	Seen    map[uint64]struct{}
}

func NewBeaconReplayWindow(size uint64) *BeaconReplayWindow {
	if size == 0 {
		size = 1024
	}
	return &BeaconReplayWindow{Size: size, Highest: -1, Seen: map[uint64]struct{}{}}
}

func (w *BeaconReplayWindow) Accepts(counter uint64) bool {
	if w == nil {
		return true
	}
	if w.Highest < 0 || int64(counter) > w.Highest {
		return true
	}
	if int64(counter) < w.Highest-int64(w.Size) {
		return false
	}
	_, ok := w.Seen[counter]
	return !ok
}

func (w *BeaconReplayWindow) Remember(counter uint64) {
	if w == nil {
		return
	}
	if int64(counter) > w.Highest {
		w.Highest = int64(counter)
		if w.Seen == nil {
			w.Seen = map[uint64]struct{}{}
		}
		for seen := range w.Seen {
			if int64(seen) < w.Highest-int64(w.Size) {
				delete(w.Seen, seen)
			}
		}
	}
	w.Seen[counter] = struct{}{}
}

// BeaconOpenFrame authenticates and decrypts one protocol frame.
func BeaconOpenFrame(keys *BeaconSessionKeys, direction byte, frame, aad []byte, replay *BeaconReplayWindow) ([]byte, error) {
	if len(frame) < beaconFrameHeaderLen+16 {
		return nil, errors.New("frame length invalid")
	}
	if string(frame[:4]) != beaconProtocolMagic {
		return nil, errors.New("frame magic mismatch")
	}
	if frame[4] != beaconProtocolVer {
		return nil, fmt.Errorf("unsupported protocol version: %d", frame[4])
	}
	if frame[5] != direction {
		return nil, errors.New("frame direction mismatch")
	}
	counter := binary.BigEndian.Uint64(frame[6:14])
	if replay != nil && !replay.Accepts(counter) {
		return nil, errors.New("replayed or expired frame counter")
	}
	key, err := keys.keyFor(direction)
	if err != nil {
		return nil, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, 12)
	binary.BigEndian.PutUint64(nonce[4:], counter)
	plaintext, err := gcm.Open(nil, nonce, frame[beaconFrameHeaderLen:], append(append([]byte{}, frame[:beaconFrameHeaderLen]...), aad...))
	if err != nil {
		return nil, errors.New("frame authentication failed")
	}
	if replay != nil {
		replay.Remember(counter)
	}
	return plaintext, nil
}

func BeaconNewCounter() (uint64, error) {
	var raw [8]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return 0, err
	}
	return uint64(binary.BigEndian.Uint64(raw[:])&((1<<62)-1)) + 1, nil
}

// BeaconRatchetSession is the forward-secure message-key ratchet derived from
// established LazyBeacon/2 session keys. Mirrors modules/key_ratchet.py.
type BeaconRatchetSession struct {
	rootKey     []byte
	sendChain   []byte
	recvChain   []byte
	epoch       uint64
	sendCounter uint64
	recvCounter uint64
	responder   bool
	skipped     map[uint64][]byte
}

func beaconRatchetHKDF(secret []byte, info []byte) ([]byte, error) {
	return hkdf.Key(sha256.New, secret, []byte("lazyown-ratchet-v1"), string(info), 32)
}

func beaconRatchetMessageKey(chainKey []byte, counter uint64) ([]byte, error) {
	var info [8]byte
	binary.BigEndian.PutUint64(info[:], counter)
	return beaconRatchetHKDF(chainKey, info[:])
}

func beaconRatchetNextChain(chainKey []byte) ([]byte, error) {
	return beaconRatchetHKDF(chainKey, []byte("-next"))
}

func beaconRatchetEpochChain(rootKey []byte, info string, epoch uint64) ([]byte, error) {
	buf := make([]byte, len(info)+8)
	copy(buf, info)
	binary.BigEndian.PutUint64(buf[len(info):], epoch)
	return beaconRatchetHKDF(rootKey, buf)
}

// NewBeaconRatchetForSession derives an epoch ratchet from both session keys.
func NewBeaconRatchetForSession(keys *BeaconSessionKeys, role string) (*BeaconRatchetSession, error) {
	if keys == nil || len(keys.BeaconToC2) != 32 || len(keys.C2ToBeacon) != 32 {
		return nil, errors.New("invalid beacon session keys")
	}
	material := append(append([]byte{}, keys.BeaconToC2...), keys.C2ToBeacon...)
	root, err := hkdf.Key(sha256.New, material, keys.TranscriptHash, "lazybeacon/2 session keys\x00ratchet-root", 32)
	if err != nil {
		return nil, err
	}
	r := &BeaconRatchetSession{
		rootKey:   root,
		responder: role == "responder",
		skipped:   map[uint64][]byte{},
	}
	sendInfo, recvInfo := "lazyown-ratchet-send", "lazyown-ratchet-recv"
	if r.responder {
		sendInfo, recvInfo = recvInfo, sendInfo
	}
	r.sendChain, err = beaconRatchetEpochChain(root, sendInfo, 0)
	if err != nil {
		return nil, err
	}
	r.recvChain, err = beaconRatchetEpochChain(root, recvInfo, 0)
	if err != nil {
		return nil, err
	}
	return r, nil
}

// Advance moves the ratchet to the next epoch and discards old keys.
func (r *BeaconRatchetSession) Advance() error {
	if r == nil || len(r.rootKey) != 32 {
		return errors.New("ratchet session is not initialized")
	}
	nextRoot, err := beaconRatchetEpochChain(r.rootKey, "lazyown-ratchet-root", r.epoch)
	if err != nil {
		return err
	}
	nextEpoch := r.epoch + 1
	sendInfo, recvInfo := "lazyown-ratchet-send", "lazyown-ratchet-recv"
	if r.responder {
		sendInfo, recvInfo = recvInfo, sendInfo
	}
	sendChain, err := beaconRatchetEpochChain(nextRoot, sendInfo, nextEpoch)
	if err != nil {
		return err
	}
	recvChain, err := beaconRatchetEpochChain(nextRoot, recvInfo, nextEpoch)
	if err != nil {
		return err
	}
	r.rootKey, r.sendChain, r.recvChain = nextRoot, sendChain, recvChain
	r.epoch = nextEpoch
	r.sendCounter = 0
	r.recvCounter = 0
	r.skipped = map[uint64][]byte{}
	return nil
}

func (r *BeaconRatchetSession) recvKey(epoch, counter uint64) ([]byte, error) {
	if epoch != r.epoch {
		return nil, errors.New("stale or unknown ratchet epoch")
	}
	if cached, ok := r.skipped[counter]; ok {
		delete(r.skipped, counter)
		return cached, nil
	}
	if counter < r.recvCounter {
		return nil, errors.New("replayed ratchet counter")
	}
	if counter-r.recvCounter > 64 {
		return nil, errors.New("counter beyond skipped-key window")
	}
	for r.recvCounter < counter {
		key, err := beaconRatchetMessageKey(r.recvChain, r.recvCounter)
		if err != nil {
			return nil, err
		}
		r.skipped[r.recvCounter] = key
		r.recvChain, err = beaconRatchetNextChain(r.recvChain)
		if err != nil {
			return nil, err
		}
		r.recvCounter++
	}
	key, err := beaconRatchetMessageKey(r.recvChain, r.recvCounter)
	if err != nil {
		return nil, err
	}
	r.recvChain, err = beaconRatchetNextChain(r.recvChain)
	if err != nil {
		return nil, err
	}
	r.recvCounter++
	if len(r.skipped) > 64 {
		for k := range r.skipped {
			if len(r.skipped) <= 64 {
				break
			}
			delete(r.skipped, k)
		}
	}
	return key, nil
}

// Seal encrypts one message with the next one-time send key.
func (r *BeaconRatchetSession) Seal(plaintext, aad []byte) (uint64, uint64, []byte, error) {
	if r == nil || len(r.sendChain) != 32 {
		return 0, 0, nil, errors.New("ratchet session is not initialized")
	}
	counter := r.sendCounter
	key, err := beaconRatchetMessageKey(r.sendChain, counter)
	if err != nil {
		return 0, 0, nil, err
	}
	next, err := beaconRatchetNextChain(r.sendChain)
	if err != nil {
		return 0, 0, nil, err
	}
	r.sendChain = next
	r.sendCounter++
	block, err := aes.NewCipher(key)
	if err != nil {
		return 0, 0, nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return 0, 0, nil, err
	}
	var nonce [12]byte
	binary.BigEndian.PutUint64(nonce[4:], counter)
	authAAD := append(append([]byte{}, aad...), make([]byte, 8)...)
	binary.BigEndian.PutUint64(authAAD[len(aad):], r.epoch)
	sealed := gcm.Seal(nil, nonce[:], plaintext, authAAD)
	blob := append(append([]byte{}, nonce[:]...), sealed...)
	return r.epoch, counter, blob, nil
}

// Open decrypts one message with the one-time receive key for its epoch/counter.
func (r *BeaconRatchetSession) Open(epoch, counter uint64, blob, aad []byte) ([]byte, error) {
	if r == nil || len(r.recvChain) != 32 {
		return nil, errors.New("ratchet session is not initialized")
	}
	if len(blob) < 12+16 {
		return nil, errors.New("truncated ratchet message")
	}
	key, err := r.recvKey(epoch, counter)
	if err != nil {
		return nil, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	authAAD := append(append([]byte{}, aad...), make([]byte, 8)...)
	binary.BigEndian.PutUint64(authAAD[len(aad):], epoch)
	plaintext, err := gcm.Open(nil, blob[:12], blob[12:], authAAD)
	if err != nil {
		return nil, errors.New("ratchet authentication failed")
	}
	return plaintext, nil
}
