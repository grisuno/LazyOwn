//go:build !ignore

package main

// Unified LazyBeacon/2 Go protocol primitives: hybrid X25519 + ML-KEM-768
// handshake with server reply authentication, HKDF-SHA256 session keys,
// AES-256-GCM framed envelopes and the transport epoch ratchet.
// Mirrors modules/beacon_protocol.py and external/.exploit/beacon/lb2 byte-for-byte.

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/hkdf"
	"crypto/hmac"
	"crypto/mlkem"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"runtime"
)

const (
	BeaconProtocolID     = "lazybeacon/2"
	BeaconProtocolKEM    = "X25519+ML-KEM-768"
	beaconProtocolMagic  = "LZB2"
	beaconProtocolVer    = byte(2)
	beaconDirectionB2C   = byte(0)
	beaconDirectionC2B   = byte(1)
	beaconFrameHeaderLen = 14
	beaconMaxFrameBytes  = 16 * 1024 * 1024
	maxBeaconCounter     = uint64((1 << 63) - 1)
	beaconAuthDomain     = "lazybeacon/2 server auth\x00"
	ratchetAdvanceMsg    = uint64(256)
	ratchetMaxSkipped    = 64
	ratchetFrameMagic    = "LZB2R"
	ratchetFrameVer      = byte(1)
	ratchetFrameHdrLen   = 5 + 1 + 1 + 8 + 8
)

type beaconHandshakeMessage struct {
	Protocol string `json:"protocol"`
	KEM      string `json:"kem"`
	X25519   []byte `json:"x25519"`
	MLKEM768 []byte `json:"mlkem768"`
	Auth     []byte `json:"auth,omitempty"`
}

type BeaconSessionKeys struct {
	BeaconToC2     []byte
	C2ToBeacon     []byte
	TranscriptHash []byte
}

type BeaconServerIdentity struct {
	private *ecdh.PrivateKey
}

// GenerateBeaconServerIdentity returns a fresh static X25519 server identity.
func GenerateBeaconServerIdentity() (*BeaconServerIdentity, error) {
	priv, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	return &BeaconServerIdentity{private: priv}, nil
}

// NewBeaconServerIdentityFromPrivate loads a static identity from 32 bytes.
func NewBeaconServerIdentityFromPrivate(raw []byte) (*BeaconServerIdentity, error) {
	if len(raw) != 32 {
		return nil, errors.New("server identity private key must be 32 bytes")
	}
	allZero := true
	for _, b := range raw {
		if b != 0 {
			allZero = false
			break
		}
	}
	if allZero {
		return nil, errors.New("invalid server identity private key")
	}
	priv, err := ecdh.X25519().NewPrivateKey(raw)
	if err != nil {
		return nil, err
	}
	return &BeaconServerIdentity{private: priv}, nil
}

// PublicBytes returns the raw 32-byte server public key to pin on beacons.
func (id *BeaconServerIdentity) PublicBytes() []byte {
	if id == nil || id.private == nil {
		return nil
	}
	return append([]byte{}, id.private.PublicKey().Bytes()...)
}

type BeaconHybridClient struct {
	xPrivate *ecdh.PrivateKey
	mlkem    *mlkem.DecapsulationKey768
	hello    []byte
	keys     *BeaconSessionKeys
	pinned   []byte
}

type BeaconHybridResponder struct{}

// NewBeaconHybridClient creates the initiator half of a hybrid handshake.
// An optional pinned server public key can be supplied here or to Finish.
func NewBeaconHybridClient(pinned ...[]byte) (*BeaconHybridClient, error) {
	xPriv, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	dk, err := mlkem.GenerateKey768()
	if err != nil {
		return nil, err
	}
	var pin []byte
	if len(pinned) > 0 && len(pinned[0]) > 0 {
		pin = append([]byte{}, pinned[0]...)
	}
	return &BeaconHybridClient{xPrivate: xPriv, mlkem: dk, pinned: pin}, nil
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

func beaconServerAuthTranscript(hello, serverXPub, mlkemCt []byte) []byte {
	out := make([]byte, 0, len(beaconAuthDomain)+len(BeaconProtocolID)+len(BeaconProtocolKEM)+len(hello)+len(serverXPub)+len(mlkemCt)+3)
	out = append(out, beaconAuthDomain...)
	out = append(out, BeaconProtocolID...)
	out = append(out, 0)
	out = append(out, BeaconProtocolKEM...)
	out = append(out, 0)
	out = append(out, hello...)
	out = append(out, 0)
	out = append(out, serverXPub...)
	out = append(out, mlkemCt...)
	return out
}

func beaconServerAuthTag(sharedStatic, transcript []byte) ([]byte, error) {
	if len(sharedStatic) != 32 {
		return nil, errors.New("invalid server authentication shared secret")
	}
	allZero := true
	for _, b := range sharedStatic {
		if b != 0 {
			allZero = false
			break
		}
	}
	if allZero {
		return nil, errors.New("invalid server authentication shared secret")
	}
	salt := sha256.Sum256([]byte(beaconAuthDomain))
	authKey, err := hkdf.Key(sha256.New, sharedStatic, salt[:], string(transcript), 32)
	if err != nil {
		return nil, err
	}
	mac := hmac.New(sha256.New, authKey)
	mac.Write(transcript)
	return mac.Sum(nil), nil
}

// Finish consumes the server handshake reply, verifies the pinned server
// authentication tag and derives session keys.
func (c *BeaconHybridClient) Finish(reply []byte, pinned ...[]byte) (*BeaconSessionKeys, error) {
	if c == nil || c.xPrivate == nil || c.mlkem == nil {
		return nil, errors.New("hybrid client is not initialized")
	}
	if c.keys != nil {
		return nil, errors.New("hybrid handshake already finished")
	}
	pin := c.pinned
	if len(pinned) > 0 {
		pin = pinned[0]
	}
	if len(pin) != 32 {
		return nil, errors.New("pinned server public key required")
	}
	var msg beaconHandshakeMessage
	if err := json.Unmarshal(reply, &msg); err != nil {
		return nil, fmt.Errorf("malformed handshake reply: %w", err)
	}
	if msg.Protocol != BeaconProtocolID || msg.KEM != BeaconProtocolKEM {
		return nil, errors.New("handshake reply protocol mismatch")
	}
	if len(msg.X25519) != 32 || len(msg.MLKEM768) != 1088 {
		return nil, errors.New("invalid handshake reply key length")
	}
	if len(msg.Auth) != 32 {
		return nil, errors.New("server authentication missing")
	}
	pinnedKey, err := ecdh.X25519().NewPublicKey(pin)
	if err != nil {
		return nil, err
	}
	sharedStatic, err := c.xPrivate.ECDH(pinnedKey)
	if err != nil {
		return nil, err
	}
	serverPub, err := ecdh.X25519().NewPublicKey(msg.X25519)
	if err != nil {
		return nil, err
	}
	sharedX, err := c.xPrivate.ECDH(serverPub)
	if err != nil {
		return nil, err
	}
	hello, err := c.Hello()
	if err != nil {
		return nil, err
	}
	transcript := beaconServerAuthTranscript(hello, msg.X25519, msg.MLKEM768)
	expected, err := beaconServerAuthTag(sharedStatic, transcript)
	if err != nil {
		return nil, err
	}
	if !hmac.Equal(msg.Auth, expected) {
		return nil, errors.New("server authentication failed")
	}
	sharedM, err := c.mlkem.Decapsulate(msg.MLKEM768)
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

// Respond performs the server half of one LazyBeacon/2 handshake with the
// static server identity used to authenticate the reply.
func (r *BeaconHybridResponder) Respond(hello []byte, identities ...*BeaconServerIdentity) ([]byte, *BeaconSessionKeys, error) {
	if len(identities) == 0 || identities[0] == nil || identities[0].private == nil {
		return nil, nil, errors.New("server identity required")
	}
	identity := identities[0]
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
	sharedStatic, err := identity.private.ECDH(clientPub)
	if err != nil {
		return nil, nil, err
	}
	clientMLKEM, err := mlkem.NewEncapsulationKey768(msg.MLKEM768)
	if err != nil {
		return nil, nil, err
	}
	sharedM, ciphertext := clientMLKEM.Encapsulate()
	serverXPub := serverPriv.PublicKey().Bytes()
	transcript := beaconServerAuthTranscript(hello, serverXPub, ciphertext)
	auth, err := beaconServerAuthTag(sharedStatic, transcript)
	if err != nil {
		return nil, nil, err
	}
	replyMsg := beaconHandshakeMessage{
		Protocol: BeaconProtocolID,
		KEM:      BeaconProtocolKEM,
		X25519:   serverXPub,
		MLKEM768: ciphertext,
		Auth:     auth,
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

func wipeBytes(buf []byte) {
	if len(buf) == 0 {
		return
	}
	clear(buf)
	runtime.KeepAlive(buf)
}

// Close zeroizes the session keys.
func (k *BeaconSessionKeys) Close() {
	if k == nil {
		return
	}
	wipeBytes(k.BeaconToC2)
	wipeBytes(k.C2ToBeacon)
	wipeBytes(k.TranscriptHash)
}

// BeaconSealFrame encrypts one AES-256-GCM frame with explicit direction,
// monotonic counter and associated data.
func BeaconSealFrame(keys *BeaconSessionKeys, direction byte, counter uint64, plaintext, aad []byte) ([]byte, error) {
	if counter > maxBeaconCounter {
		return nil, fmt.Errorf("counter out of range: %d", counter)
	}
	if len(plaintext) > beaconMaxFrameBytes {
		return nil, errors.New("frame plaintext too large")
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
	saad := append(append([]byte{}, header...), aad...)
	sealed := gcm.Seal(nil, nonce, plaintext, saad)
	return append(header, sealed...), nil
}

// BeaconReplayWindow tracks authenticated counters for one direction.
type BeaconReplayWindow struct {
	Size        uint64
	Highest     uint64
	Initialized bool
	Seen        map[uint64]struct{}
}

func NewBeaconReplayWindow(size uint64) *BeaconReplayWindow {
	if size == 0 {
		size = 1024
	}
	return &BeaconReplayWindow{Size: size, Seen: map[uint64]struct{}{}}
}

func (w *BeaconReplayWindow) Accepts(counter uint64) bool {
	if counter > maxBeaconCounter {
		return false
	}
	if w == nil {
		return true
	}
	if !w.Initialized || counter > w.Highest {
		return true
	}
	if w.Highest-counter >= w.Size {
		return false
	}
	_, ok := w.Seen[counter]
	return !ok
}

func (w *BeaconReplayWindow) Remember(counter uint64) {
	if w == nil || counter > maxBeaconCounter {
		return
	}
	if w.Seen == nil {
		w.Seen = map[uint64]struct{}{}
	}
	if !w.Initialized || counter > w.Highest {
		w.Initialized = true
		w.Highest = counter
		for seen := range w.Seen {
			if seen > counter || (counter-seen >= w.Size && seen != counter) {
				delete(w.Seen, seen)
			}
		}
	}
	if w.Highest-counter < w.Size {
		w.Seen[counter] = struct{}{}
	}
}

// BeaconOpenFrame authenticates and decrypts one protocol frame.
func BeaconOpenFrame(keys *BeaconSessionKeys, direction byte, frame, aad []byte, replay *BeaconReplayWindow) ([]byte, error) {
	if len(frame) < beaconFrameHeaderLen+16 {
		return nil, errors.New("frame length invalid")
	}
	if len(frame) > beaconFrameHeaderLen+beaconMaxFrameBytes+16 {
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
	if counter > maxBeaconCounter {
		return nil, errors.New("frame counter out of range")
	}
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
	saad := append(append([]byte{}, frame[:beaconFrameHeaderLen]...), aad...)
	plaintext, err := gcm.Open(nil, nonce, frame[beaconFrameHeaderLen:], saad)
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

type beaconSkippedKey struct {
	counter uint64
	key     []byte
}

// BeaconRatchetSession is the forward-secure message-key ratchet derived from
// established LazyBeacon/2 session keys. Mirrors modules/key_ratchet.py.
// Forward secrecy is symmetric-chain only (no DH ratchet / post-compromise healing).
type BeaconRatchetSession struct {
	rootKey     []byte
	sendChain   []byte
	recvChain   []byte
	epoch       uint64
	sendCounter uint64
	recvCounter uint64
	responder   bool
	skipped     []beaconSkippedKey
	closed      bool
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

func beaconRatchetDirection(responder bool, sealing bool) byte {
	if responder {
		if sealing {
			return beaconDirectionC2B
		}
		return beaconDirectionB2C
	}
	if sealing {
		return beaconDirectionB2C
	}
	return beaconDirectionC2B
}

func beaconRatchetAAD(direction byte, epoch, counter uint64, aad []byte) []byte {
	out := make([]byte, 0, len("lazyown-ratchet-v1\x00")+1+8+8+len(aad))
	out = append(out, []byte("lazyown-ratchet-v1\x00")...)
	out = append(out, direction)
	var buf [8]byte
	binary.BigEndian.PutUint64(buf[:], epoch)
	out = append(out, buf[:]...)
	binary.BigEndian.PutUint64(buf[:], counter)
	out = append(out, buf[:]...)
	out = append(out, aad...)
	return out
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

func (r *BeaconRatchetSession) deriveNextEpoch() (root, send, recv []byte, nextEpoch uint64, err error) {
	root, err = beaconRatchetEpochChain(r.rootKey, "lazyown-ratchet-root", r.epoch)
	if err != nil {
		return nil, nil, nil, 0, err
	}
	nextEpoch = r.epoch + 1
	sendInfo, recvInfo := "lazyown-ratchet-send", "lazyown-ratchet-recv"
	if r.responder {
		sendInfo, recvInfo = recvInfo, sendInfo
	}
	send, err = beaconRatchetEpochChain(root, sendInfo, nextEpoch)
	if err != nil {
		return nil, nil, nil, 0, err
	}
	recv, err = beaconRatchetEpochChain(root, recvInfo, nextEpoch)
	if err != nil {
		return nil, nil, nil, 0, err
	}
	return root, send, recv, nextEpoch, nil
}

// Advance moves the ratchet to the next epoch and discards old keys.
func (r *BeaconRatchetSession) Advance() error {
	if r == nil || len(r.rootKey) != 32 || r.closed {
		return errors.New("ratchet session is not initialized")
	}
	if r.epoch >= maxBeaconCounter {
		return errors.New("ratchet epoch exhausted")
	}
	root, send, recv, nextEpoch, err := r.deriveNextEpoch()
	if err != nil {
		return err
	}
	wipeBytes(r.rootKey)
	wipeBytes(r.sendChain)
	wipeBytes(r.recvChain)
	for _, entry := range r.skipped {
		wipeBytes(entry.key)
	}
	r.rootKey, r.sendChain, r.recvChain = root, send, recv
	r.epoch = nextEpoch
	r.sendCounter = 0
	r.recvCounter = 0
	r.skipped = nil
	return nil
}

// Close zeroizes all ratchet key material.
func (r *BeaconRatchetSession) Close() {
	if r == nil || r.closed {
		return
	}
	wipeBytes(r.rootKey)
	wipeBytes(r.sendChain)
	wipeBytes(r.recvChain)
	for _, entry := range r.skipped {
		wipeBytes(entry.key)
	}
	r.skipped = nil
	r.sendCounter = 0
	r.recvCounter = 0
	r.closed = true
}

func cloneSkipped(in []beaconSkippedKey) []beaconSkippedKey {
	out := make([]beaconSkippedKey, len(in))
	for i, entry := range in {
		out[i] = beaconSkippedKey{counter: entry.counter, key: append([]byte{}, entry.key...)}
	}
	return out
}

func planRatchetRecv(epoch, counter uint64, recvChain []byte, recvCounter uint64, skipped []beaconSkippedKey) (key, nextChain []byte, nextCounter uint64, nextSkipped []beaconSkippedKey, err error) {
	if counter > maxBeaconCounter {
		return nil, nil, 0, nil, errors.New("ratchet counter out of range")
	}
	if epoch > maxBeaconCounter {
		return nil, nil, 0, nil, errors.New("ratchet epoch out of range")
	}
	nextChain = append([]byte{}, recvChain...)
	nextCounter = recvCounter
	nextSkipped = cloneSkipped(skipped)
	for i, entry := range nextSkipped {
		if entry.counter == counter {
			key = append([]byte{}, entry.key...)
			wipeBytes(nextSkipped[i].key)
			nextSkipped = append(nextSkipped[:i], nextSkipped[i+1:]...)
			return key, nextChain, nextCounter, nextSkipped, nil
		}
	}
	if counter < nextCounter {
		return nil, nil, 0, nil, errors.New("replayed ratchet counter")
	}
	if counter-nextCounter > ratchetMaxSkipped {
		return nil, nil, 0, nil, errors.New("counter beyond skipped-key window")
	}
	for nextCounter < counter {
		skippedKey, kerr := beaconRatchetMessageKey(nextChain, nextCounter)
		if kerr != nil {
			return nil, nil, 0, nil, kerr
		}
		nextSkipped = append(nextSkipped, beaconSkippedKey{counter: nextCounter, key: skippedKey})
		for len(nextSkipped) > ratchetMaxSkipped {
			wipeBytes(nextSkipped[0].key)
			nextSkipped = nextSkipped[1:]
		}
		nextChain, kerr = beaconRatchetNextChain(nextChain)
		if kerr != nil {
			return nil, nil, 0, nil, kerr
		}
		nextCounter++
	}
	key, err = beaconRatchetMessageKey(nextChain, nextCounter)
	if err != nil {
		return nil, nil, 0, nil, err
	}
	nextChain, err = beaconRatchetNextChain(nextChain)
	if err != nil {
		return nil, nil, 0, nil, err
	}
	nextCounter++
	return key, nextChain, nextCounter, nextSkipped, nil
}

// Seal encrypts one message with the next one-time send key.
func (r *BeaconRatchetSession) Seal(plaintext, aad []byte) (uint64, uint64, []byte, error) {
	if r == nil || len(r.sendChain) != 32 || r.closed {
		return 0, 0, nil, errors.New("ratchet session is not initialized")
	}
	if len(plaintext) > beaconMaxFrameBytes {
		return 0, 0, nil, errors.New("ratchet plaintext too large")
	}
	if r.sendCounter > maxBeaconCounter || r.epoch > maxBeaconCounter {
		return 0, 0, nil, errors.New("ratchet counter out of range")
	}
	msgEpoch := r.epoch
	counter := r.sendCounter
	key, err := beaconRatchetMessageKey(r.sendChain, counter)
	if err != nil {
		return 0, 0, nil, err
	}
	next, err := beaconRatchetNextChain(r.sendChain)
	if err != nil {
		wipeBytes(key)
		return 0, 0, nil, err
	}
	wipeBytes(r.sendChain)
	r.sendChain = next
	r.sendCounter++
	block, err := aes.NewCipher(key)
	if err != nil {
		wipeBytes(key)
		return 0, 0, nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		wipeBytes(key)
		return 0, 0, nil, err
	}
	var nonce [12]byte
	binary.BigEndian.PutUint64(nonce[4:], counter)
	direction := beaconRatchetDirection(r.responder, true)
	fullAAD := beaconRatchetAAD(direction, msgEpoch, counter, aad)
	sealed := gcm.Seal(nil, nonce[:], plaintext, fullAAD)
	wipeBytes(key)
	blob := append(append([]byte{}, nonce[:]...), sealed...)
	if r.sendCounter >= ratchetAdvanceMsg && r.epoch < maxBeaconCounter {
		if aerr := r.Advance(); aerr != nil {
			return 0, 0, nil, aerr
		}
	}
	return msgEpoch, counter, blob, nil
}

// Open decrypts one message with the one-time receive key for its epoch/counter.
// State transitions are committed only after AEAD authentication succeeds.
func (r *BeaconRatchetSession) Open(epoch, counter uint64, blob, aad []byte) ([]byte, error) {
	if r == nil || len(r.recvChain) != 32 || r.closed {
		return nil, errors.New("ratchet session is not initialized")
	}
	if len(blob) < 12+16 {
		return nil, errors.New("truncated ratchet message")
	}
	if len(blob) > beaconMaxFrameBytes+12+16 {
		return nil, errors.New("ratchet message too large")
	}
	if counter > maxBeaconCounter || epoch > maxBeaconCounter {
		return nil, errors.New("ratchet coordinates out of range")
	}
	var nonce [12]byte
	binary.BigEndian.PutUint64(nonce[4:], counter)
	if !hmac.Equal(blob[:12], nonce[:]) {
		return nil, errors.New("ratchet nonce does not match counter")
	}
	if epoch != r.epoch && epoch != r.epoch+1 {
		return nil, errors.New("stale or unknown ratchet epoch")
	}
	baseRoot := r.rootKey
	baseSend := r.sendChain
	baseRecv := r.recvChain
	baseEpoch := r.epoch
	baseSendCounter := r.sendCounter
	baseRecvCounter := r.recvCounter
	baseSkipped := r.skipped
	epochForUse := epoch
	advanced := false
	if epoch == r.epoch+1 {
		if r.epoch >= maxBeaconCounter {
			return nil, errors.New("ratchet epoch exhausted")
		}
		root, send, recv, nextEpoch, err := r.deriveNextEpoch()
		if err != nil {
			return nil, err
		}
		baseRoot = root
		baseSend = send
		baseRecv = recv
		baseEpoch = nextEpoch
		baseSendCounter = 0
		baseRecvCounter = 0
		baseSkipped = nil
		epochForUse = nextEpoch
		advanced = true
	}
	key, nextChain, nextCounter, nextSkipped, err := planRatchetRecv(epochForUse, counter, baseRecv, baseRecvCounter, baseSkipped)
	if err != nil {
		if advanced {
			wipeBytes(baseRoot)
			wipeBytes(baseSend)
			wipeBytes(baseRecv)
		}
		return nil, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		wipeBytes(key)
		wipeBytes(nextChain)
		for _, entry := range nextSkipped {
			wipeBytes(entry.key)
		}
		if advanced {
			wipeBytes(baseRoot)
			wipeBytes(baseSend)
			wipeBytes(baseRecv)
		}
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		wipeBytes(key)
		wipeBytes(nextChain)
		for _, entry := range nextSkipped {
			wipeBytes(entry.key)
		}
		if advanced {
			wipeBytes(baseRoot)
			wipeBytes(baseSend)
			wipeBytes(baseRecv)
		}
		return nil, err
	}
	direction := beaconRatchetDirection(r.responder, false)
	fullAAD := beaconRatchetAAD(direction, epochForUse, counter, aad)
	plaintext, err := gcm.Open(nil, nonce[:], blob[12:], fullAAD)
	wipeBytes(key)
	if err != nil {
		wipeBytes(nextChain)
		for _, entry := range nextSkipped {
			wipeBytes(entry.key)
		}
		if advanced {
			wipeBytes(baseRoot)
			wipeBytes(baseSend)
			wipeBytes(baseRecv)
		}
		return nil, errors.New("ratchet authentication failed")
	}
	wipeBytes(r.recvChain)
	for _, entry := range r.skipped {
		wipeBytes(entry.key)
	}
	r.recvChain = nextChain
	r.recvCounter = nextCounter
	r.skipped = nextSkipped
	if advanced {
		wipeBytes(r.rootKey)
		wipeBytes(r.sendChain)
		wipeBytes(baseRecv)
		r.rootKey = baseRoot
		r.sendChain = baseSend
		r.epoch = baseEpoch
		r.sendCounter = baseSendCounter
	}
	return plaintext, nil
}

// BuildBeaconRatchetHeader builds the versioned transport envelope header.
func BuildBeaconRatchetHeader(direction byte, epoch, counter uint64) ([]byte, error) {
	if direction != beaconDirectionB2C && direction != beaconDirectionC2B {
		return nil, errors.New("invalid direction")
	}
	if epoch > maxBeaconCounter || counter > maxBeaconCounter {
		return nil, errors.New("ratchet coordinates out of range")
	}
	header := make([]byte, ratchetFrameHdrLen)
	copy(header[:5], ratchetFrameMagic)
	header[5] = ratchetFrameVer
	header[6] = direction
	binary.BigEndian.PutUint64(header[7:15], epoch)
	binary.BigEndian.PutUint64(header[15:23], counter)
	return header, nil
}

// ParseBeaconRatchetHeader validates and splits a transport ratchet frame.
func ParseBeaconRatchetHeader(frame []byte) ([]byte, byte, uint64, uint64, []byte, error) {
	if len(frame) < ratchetFrameHdrLen+12+16 {
		return nil, 0, 0, 0, nil, errors.New("ratchet frame length invalid")
	}
	if len(frame) > ratchetFrameHdrLen+beaconMaxFrameBytes+12+16 {
		return nil, 0, 0, 0, nil, errors.New("ratchet frame length invalid")
	}
	if string(frame[:5]) != ratchetFrameMagic {
		return nil, 0, 0, 0, nil, errors.New("ratchet frame magic mismatch")
	}
	if frame[5] != ratchetFrameVer {
		return nil, 0, 0, 0, nil, fmt.Errorf("unsupported ratchet frame version: %d", frame[5])
	}
	direction := frame[6]
	if direction != beaconDirectionB2C && direction != beaconDirectionC2B {
		return nil, 0, 0, 0, nil, errors.New("ratchet frame direction invalid")
	}
	epoch := binary.BigEndian.Uint64(frame[7:15])
	counter := binary.BigEndian.Uint64(frame[15:23])
	if epoch > maxBeaconCounter || counter > maxBeaconCounter {
		return nil, 0, 0, 0, nil, errors.New("ratchet frame coordinates out of range")
	}
	return frame[:ratchetFrameHdrLen], direction, epoch, counter, frame[ratchetFrameHdrLen:], nil
}

// SealFrame seals plaintext in the versioned transport ratchet envelope.
func (r *BeaconRatchetSession) SealFrame(direction byte, plaintext, aad []byte) ([]byte, error) {
	if r == nil || len(r.sendChain) != 32 || r.closed {
		return nil, errors.New("ratchet session is not initialized")
	}
	if direction != beaconRatchetDirection(r.responder, true) {
		return nil, errors.New("ratchet frame direction mismatch")
	}
	header, err := BuildBeaconRatchetHeader(direction, r.epoch, r.sendCounter)
	if err != nil {
		return nil, err
	}
	fullAAD := append(append([]byte{}, header...), aad...)
	_, _, blob, err := r.Seal(plaintext, fullAAD)
	if err != nil {
		return nil, err
	}
	return append(header, blob...), nil
}

// OpenFrame opens one versioned transport ratchet envelope.
func (r *BeaconRatchetSession) OpenFrame(direction byte, frame, aad []byte) ([]byte, error) {
	if r == nil || len(r.recvChain) != 32 || r.closed {
		return nil, errors.New("ratchet session is not initialized")
	}
	if direction != beaconRatchetDirection(r.responder, false) {
		return nil, errors.New("ratchet frame direction mismatch")
	}
	header, gotDir, epoch, counter, blob, err := ParseBeaconRatchetHeader(frame)
	if err != nil {
		return nil, err
	}
	if gotDir != direction {
		return nil, errors.New("ratchet frame direction mismatch")
	}
	fullAAD := append(append([]byte{}, header...), aad...)
	return r.Open(epoch, counter, blob, fullAAD)
}
