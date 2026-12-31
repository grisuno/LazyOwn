import Testme.Value
import Testme.Prim

namespace Testme

namespace Value

/-- Four lowercase hex digits of a code point, zero padded. -/
def hex4 (n : Nat) : List Char :=
  let digits := Nat.toDigits 16 n
  List.replicate (4 - digits.length) '0' ++ digits

/-- One character escaped the way `json.dumps` escapes it by default. -/
def escapeChar (c : Char) : List Char :=
  if c = '"' then ['\\', '"']
  else if c = '\\' then ['\\', '\\']
  else if c = '\n' then ['\\', 'n']
  else if c = '\r' then ['\\', 'r']
  else if c = '\t' then ['\\', 't']
  else if c = Char.ofNat 8 then ['\\', 'b']
  else if c = Char.ofNat 12 then ['\\', 'f']
  else if c.val.toNat < 32 then '\\' :: 'u' :: hex4 c.val.toNat
  else if c.val.toNat < 127 then [c]
  else if c.val.toNat < 65536 then '\\' :: 'u' :: hex4 c.val.toNat
  else
    let n := c.val.toNat - 65536
    '\\' :: 'u' :: hex4 (55296 + n / 1024) ++ ('\\' :: 'u' :: hex4 (56320 + n % 1024))

/-- A JSON string literal (double quoted, ASCII only). -/
def quote (cs : List Char) : List Char :=
  '"' :: (cs.flatMap escapeChar) ++ ['"']

/-- Join with the `", "` separator of `json.dumps`. -/
def jsonJoin : List String → String
  | [] => ""
  | [s] => s
  | s :: rest => s ++ ", " ++ jsonJoin rest

/-- A dict key rendered as a JSON string, or none when it is not serializable. -/
def jsonKey : Value → Option String
  | .str cs => some (String.ofList (quote cs))
  | .int n => some (String.ofList (quote (toString n).toList))
  | .bool b => some (if b then "\"true\"" else "\"false\"")
  | Value.none => some "\"null\""
  | _ => Option.none

/-- The exact decimal expansion of a modeled float (`m * 2^e`).  Unlike
Python it is not the shortest round-tripping form, but parsing it back
with `json.loads` returns the same binary64 value. -/
def floatRepr (m e : Int) : String :=
  if e ≥ 0 then toString (m * 2 ^ e.toNat) ++ ".0"
  else
    let k := (-e).toNat
    let scaled := m * 5 ^ k
    let digits := toString scaled.natAbs
    let ds := digits.toList
    let body :=
      if ds.length > k then
        String.ofList (ds.take (ds.length - k)) ++ "." ++ String.ofList (ds.drop (ds.length - k))
      else
        "0." ++ String.ofList (List.replicate (k - ds.length) '0') ++ digits
    (if scaled < 0 then "-" else "") ++ body

mutual
  /-- `json.dumps` of a value, or none where Python raises `TypeError`. -/
  def toJsonString? (v : Value) : Option String :=
    match v with
    | .none => some "null"
    | .bool b => some (if b then "true" else "false")
    | .int n => some (toString n)
    | .str cs => some (String.ofList (quote cs))
    | .list xs =>
      match arrayItems xs with
      | some items => some ("[" ++ jsonJoin items ++ "]")
      | Option.none => Option.none
    | .tuple xs =>
      match arrayItems xs with
      | some items => some ("[" ++ jsonJoin items ++ "]")
      | Option.none => Option.none
    | .dict kvs =>
      match objectItems kvs with
      | some items => some ("{" ++ jsonJoin items ++ "}")
      | Option.none => Option.none
    | .bytes _ => Option.none
    | .fset _ => Option.none
    | .object _ _ => Option.none
    | .float m e => some (floatRepr m e)
    | .finf true => some "Infinity"
    | .finf false => some "-Infinity"
    | .fnan => some "NaN"

  /-- Every item of a list rendered, or none as soon as one fails. -/
  def arrayItems (xs : List Value) : Option (List String) :=
    match xs with
    | [] => some []
    | w :: rest =>
      match toJsonString? w, arrayItems rest with
      | some head, some tail => some (head :: tail)
      | _, _ => Option.none

  /-- Every `key: value` pair of a flat dict rendered, or none on failure. -/
  def objectItems (kvs : List Value) : Option (List String) :=
    match kvs with
    | [] => some []
    | k :: w :: rest =>
      match jsonKey k, toJsonString? w, objectItems rest with
      | some key, some item, some tail => some ((key ++ ": " ++ item) :: tail)
      | _, _, _ => Option.none
    | _ => Option.none
end

/-- `json.dumps(v)`: the JSON text, or the `TypeError` Python raises. -/
def jsonDumps (v : Value) : Outcome :=
  match toJsonString? v with
  | some s => .ok (.str s.toList)
  | Option.none => .exc (.typeError "Object is not JSON serializable")

/-- A JSON whitespace character. -/
def jsonSpace (c : Char) : Bool := c = ' ' || c = '\t' || c = '\n' || c = '\r'

/-- Skip leading JSON whitespace. -/
def jsonSkipWs : List Char → List Char
  | c :: rest => if jsonSpace c then jsonSkipWs rest else c :: rest
  | [] => []

/-- The numeric value of one hexadecimal digit. -/
def jsonHexVal (c : Char) : Option Nat :=
  let n := c.val.toNat
  if 48 ≤ n && n ≤ 57 then some (n - 48)
  else if 97 ≤ n && n ≤ 102 then some (n - 87)
  else if 65 ≤ n && n ≤ 70 then some (n - 55)
  else Option.none

/-- Four hexadecimal digits as one code unit. -/
def jsonHex4 : List Char → Option (Nat × List Char)
  | a :: b :: c :: d :: rest =>
    match jsonHexVal a, jsonHexVal b, jsonHexVal c, jsonHexVal d with
    | some x, some y, some z, some w => some (x * 4096 + y * 256 + z * 16 + w, rest)
    | _, _, _, _ => Option.none
  | _ => Option.none

/-- A UTF-16 high surrogate code unit. -/
def isHighSurrogate (c : Char) : Bool := 55296 ≤ c.val.toNat && c.val.toNat < 56320

/-- A UTF-16 low surrogate code unit. -/
def isLowSurrogate (c : Char) : Bool := 56320 ≤ c.val.toNat && c.val.toNat < 57344

/-- The body of a JSON string after the opening quote: the decoded
characters and the rest after the closing quote.  `pending` holds a high
surrogate waiting for its low half; lone surrogates are dropped because
Lean `Char` cannot represent them (Python keeps them). -/
def jsonStringBody (acc : List Char) (pending : Option Nat) :
    List Char → Option (List Char × List Char)
  | [] => Option.none
  | '"' :: rest => some (acc.reverse, rest)
  | '\\' :: 'u' :: a :: b :: c :: d :: rest =>
    match jsonHexVal a, jsonHexVal b, jsonHexVal c, jsonHexVal d with
    | some x, some y, some z, some w =>
      let n := x * 4096 + y * 256 + z * 16 + w
      if 55296 ≤ n && n < 56320 then
        jsonStringBody acc (some n) rest
      else
        match pending with
        | some h =>
          if 56320 ≤ n && n < 57344 then
            jsonStringBody
              (Char.ofNat (65536 + (h - 55296) * 1024 + (n - 56320)) :: acc) Option.none rest
          else jsonStringBody (Char.ofNat n :: acc) Option.none rest
        | Option.none => jsonStringBody (Char.ofNat n :: acc) Option.none rest
    | _, _, _, _ => Option.none
  | '\\' :: c :: rest =>
    match c with
    | '"' => jsonStringBody ('"' :: acc) Option.none rest
    | '\\' => jsonStringBody ('\\' :: acc) Option.none rest
    | '/' => jsonStringBody ('/' :: acc) Option.none rest
    | 'b' => jsonStringBody (Char.ofNat 8 :: acc) Option.none rest
    | 'f' => jsonStringBody (Char.ofNat 12 :: acc) Option.none rest
    | 'n' => jsonStringBody ('\n' :: acc) Option.none rest
    | 'r' => jsonStringBody ('\r' :: acc) Option.none rest
    | 't' => jsonStringBody ('\t' :: acc) Option.none rest
    | _ => Option.none
  | c :: rest => jsonStringBody (c :: acc) Option.none rest

/-- The numeric value of one decimal digit. -/
def jsonDigitVal (c : Char) : Option Nat :=
  let n := c.val.toNat
  if 48 ≤ n && n ≤ 57 then some (n - 48) else Option.none

/-- The decimal digits at the head, in order, and the rest. -/
def jsonDigitList : List Char → List Nat × List Char
  | c :: rest =>
    match jsonDigitVal c with
    | some d => let (ds, r) := jsonDigitList rest; (d :: ds, r)
    | Option.none => ([], c :: rest)
  | [] => ([], [])

/-- The float a decimal significand and power of ten denote, saturating
far outside the binary64 range so the kernel never squares huge numbers. -/
def jsonDecimal (neg : Bool) (ip : Nat) (frac : List Nat) (expo : Int) : Value :=
  let fracVal := frac.foldl (fun a d => a * 10 + d) 0
  let sig := Int.ofNat (ip * 10 ^ frac.length + fracVal)
  let sig := if neg then -sig else sig
  let power := expo - Int.ofNat frac.length
  let digits := (toString sig.natAbs).length
  if power ≥ 0 then
    if power.toNat + digits > 310 then (if sig = 0 then float 0 0 else finf (!neg))
    else roundToFloat (sig * 10 ^ power.toNat) 1
  else if power + Int.ofNat digits < -325 then float 0 0
  else roundToFloat sig (10 ^ (-power).toNat)

/-- The exponent of a JSON number, or the integer without one. -/
def jsonExponent (neg : Bool) (ip : Nat) (frac : List Nat) (cs : List Char) :
    Option (Value × List Char) :=
  let (esign, cs1) := match cs with
    | '-' :: r => (true, r)
    | '+' :: r => (false, r)
    | _ => (false, cs)
  match cs1 with
  | c :: rest =>
    match jsonDigitVal c with
    | Option.none => Option.none
    | some d =>
      let (ev, cs2) := jsonDigitList rest
      let expo := (d :: ev).foldl (fun a x => a * 10 + x) 0
      let expo : Int := if esign then -(Int.ofNat expo) else Int.ofNat expo
      some (jsonDecimal neg ip frac expo, cs2)
  | [] => Option.none

/-- The tail of a JSON number after its integer part. -/
def jsonNumberTail (neg : Bool) (ip : Nat) (cs : List Char) : Option (Value × List Char) :=
  match cs with
  | '.' :: c :: rest =>
    match jsonDigitVal c with
    | Option.none => Option.none
    | some d =>
      let (ds, cs2) := jsonDigitList rest
      match cs2 with
      | 'e' :: rest2 => jsonExponent neg ip (d :: ds) rest2
      | 'E' :: rest2 => jsonExponent neg ip (d :: ds) rest2
      | _ => some (jsonDecimal neg ip (d :: ds) 0, cs2)
  | 'e' :: rest => jsonExponent neg ip [] rest
  | 'E' :: rest => jsonExponent neg ip [] rest
  | _ => some (int (if neg then -(Int.ofNat ip) else Int.ofNat ip), cs)

/-- A JSON number: an integer when it has neither fraction nor exponent,
a binary64 float otherwise. -/
def jsonNumber (cs : List Char) : Option (Value × List Char) :=
  let (neg, cs1) := match cs with
    | '-' :: rest => (true, rest)
    | _ => (false, cs)
  match cs1 with
  | c :: rest =>
    match jsonDigitVal c with
    | Option.none => Option.none
    | some d =>
      if d = 0 then
        match rest with
        | c2 :: _ =>
          match jsonDigitVal c2 with
          | some _ => Option.none
          | Option.none => jsonNumberTail neg 0 rest
        | [] => jsonNumberTail neg 0 rest
      else
        let (ds, cs2) := jsonDigitList rest
        jsonNumberTail neg (ds.foldl (fun a x => a * 10 + x) d) cs2
  | [] => Option.none

/-- The literal `text` at the head of the input. -/
def jsonLiteral (text : List Char) (value : Value) : List Char → Option (Value × List Char)
  | c :: rest =>
    match text with
    | t :: ts => if c = t then jsonLiteral ts value rest else Option.none
    | [] => some (value, c :: rest)
  | [] => if text = [] then some (value, []) else Option.none

/-- Flattened `key, value` pairs (newest first) as dict entries, last key
winning like Python's duplicate-key behavior. -/
def dictOfPairs (acc : List Value) : List Value → List Value
  | k :: v :: rest => dictOfPairs (dictSet acc k v) rest
  | _ => acc

mutual
  /-- One JSON value, nested at most `fuel` levels deep. -/
  def jsonValue (fuel : Nat) (cs : List Char) : Option (Value × List Char) :=
    match jsonSkipWs cs with
    | [] => Option.none
    | c :: rest =>
      match fuel with
      | 0 => Option.none
      | f + 1 =>
        match c with
        | '[' => match jsonArray f (jsonSkipWs rest) with
          | some (items, rest2) => some (list items, rest2)
          | Option.none => Option.none
        | '{' => match jsonObject f (jsonSkipWs rest) with
          | some (pairs, rest2) => some (dict (dictOfPairs [] pairs), rest2)
          | Option.none => Option.none
        | '"' =>
          match jsonStringBody [] Option.none rest with
          | some (body, rest2) => some (str body, rest2)
          | Option.none => Option.none
        | 't' => jsonLiteral ['r', 'u', 'e'] (bool true) rest
        | 'f' => jsonLiteral ['a', 'l', 's', 'e'] (bool false) rest
        | 'n' => jsonLiteral ['u', 'l', 'l'] Value.none rest
        | 'N' => jsonLiteral ['a', 'N'] fnan rest
        | 'I' => jsonLiteral ['n', 'f', 'i', 'n', 'i', 't', 'y'] (finf true) rest
        | '-' =>
          match rest with
          | 'I' :: rest2 => jsonLiteral ['n', 'f', 'i', 'n', 'i', 't', 'y'] (finf false) rest2
          | _ => jsonNumber ('-' :: rest)
        | _ => jsonNumber (c :: rest)

  /-- Array elements after the opening bracket. -/
  def jsonArray (fuel : Nat) (cs : List Char) : Option (List Value × List Char) :=
    match cs with
    | ']' :: rest => some ([], rest)
    | _ =>
      match fuel with
      | 0 => Option.none
      | f + 1 =>
        match jsonValue f cs with
        | Option.none => Option.none
        | some (v, rest) =>
          match jsonSkipWs rest with
          | ',' :: rest2 =>
            match jsonArray f (jsonSkipWs rest2) with
            | some (vs, rest3) => some (v :: vs, rest3)
            | Option.none => Option.none
          | ']' :: rest2 => some ([v], rest2)
          | _ => Option.none

  /-- Object members after the opening brace, newest pair first. -/
  def jsonObject (fuel : Nat) (cs : List Char) : Option (List Value × List Char) :=
    match cs with
    | '}' :: rest => some ([], rest)
    | '"' :: rest =>
      match fuel with
      | 0 => Option.none
      | f + 1 =>
        match jsonStringBody [] Option.none rest with
        | Option.none => Option.none
        | some (key, rest2) =>
          match jsonSkipWs rest2 with
          | ':' :: rest3 =>
            match jsonValue f (jsonSkipWs rest3) with
            | Option.none => Option.none
            | some (v, rest4) =>
              match jsonSkipWs rest4 with
              | ',' :: rest5 =>
                match jsonObject f (jsonSkipWs rest5) with
                | some (pairs, rest6) => some (str key :: v :: pairs, rest6)
                | Option.none => Option.none
              | '}' :: rest5 => some ([str key, v], rest5)
              | _ => Option.none
          | _ => Option.none
    | _ => Option.none
end

/-- `json.loads(s)` over the modeled values: the parsed value, or the
exception Python raises (`ValueError` on bad input, `TypeError` on
non-string input). -/
def jsonLoads (v : Value) : Outcome :=
  match v with
  | .str cs =>
    match jsonValue (cs.length + 1) cs with
    | some (value, rest) =>
      match jsonSkipWs rest with
      | [] => .ok value
      | _ => .exc (.valueError "Extra data")
    | Option.none => .exc (.valueError "Expecting value")
  | _ => .exc (.typeError "the JSON object must be str, bytes or bytearray")

end Value

end Testme
