import Testme.Value
import Testme.Builtins.Float

namespace Testme

-- The operations emitted TIR uses. Every operation is total: a value of a
-- kind the operation does not model answers a documented default (false, none),
-- the way a failed dynamic check would be visible as an exception in Python
-- once the emitter gains the full exception model.
namespace Value

def truthy : Value → Bool
  | none => false
  | bool b => b
  | int i => i != 0
  | str cs => cs != []
  | bytes bs => bs != []
  | tuple xs => xs != []
  | list xs => xs != []
  | dict kvs => kvs != []
  | fset xs => xs != []
  | float m _ => m != 0
  | finf _ => true
  | fnan => true
  | object _ _ => true

mutual
def beq : Value → Value → Bool
  | .none, .none => true
  | .bool a, .bool b => a == b
  | .int a, .int b => a == b
  | .str a, .str b => a == b
  | .bytes a, .bytes b => a == b
  | .tuple a, .tuple b => beqList a b
  | .list a, .list b => beqList a b
  | .dict a, .dict b => beqList a b
  | .fset a, .fset b => beqList a b
  | .float m e, .float n f => m == n && e == f
  | .finf p, .finf q => p == q
  | .fnan, .fnan => true
  | .object a f, .object b g => a == b && beqList f g
  | _, _ => false
def beqList : List Value → List Value → Bool
  | [], [] => true
  | x :: xs, y :: ys => Value.beq x y && beqList xs ys
  | _, _ => false
end

/-- Structural equality. Two `fset`s holding the same items in a
different order compare unequal until the canonical sorted form of PLAN.md is
modeled. -/


def eq (a b : Value) : Value := bool (Value.beq a b)

def lt : Value → Value → Value
  | int a, int b => bool (a < b)
  | float m e, float n f => bool (floatLt m e n f)
  | int a, float n f => bool (floatLt a 0 n f)
  | float m e, int b => bool (floatLt m e b 0)
  | finf p, finf q => bool (!p && q)
  | finf p, float _ _ => bool (!p)
  | float _ _, finf q => bool q
  | finf p, int _ => bool (!p)
  | int _, finf q => bool q
  | finf p, bool _ => bool (!p)
  | bool _, finf q => bool q
  | fnan, _ => bool false
  | _, fnan => bool false
  | _, _ => bool false

def le : Value → Value → Value
  | int a, int b => bool (a ≤ b)
  | float m e, float n f => bool (!(floatLt n f m e))
  | int a, float n f => bool (!(floatLt n f a 0))
  | float m e, int b => bool (!(floatLt b 0 m e))
  | finf p, finf q => bool (!p || q)
  | finf p, float _ _ => bool (!p)
  | float _ _, finf q => bool q
  | finf p, int _ => bool (!p)
  | int _, finf q => bool q
  | finf p, bool _ => bool (!p)
  | bool _, finf q => bool q
  | fnan, _ => bool false
  | _, fnan => bool false
  | _, _ => bool false

def gt : Value → Value → Value
  | int a, int b => bool (a > b)
  | float m e, float n f => bool (floatLt n f m e)
  | int a, float n f => bool (floatLt n f a 0)
  | float m e, int b => bool (floatLt b 0 m e)
  | finf p, finf q => bool (p && !q)
  | finf p, float _ _ => bool p
  | float _ _, finf q => bool (!q)
  | finf p, int _ => bool p
  | int _, finf q => bool (!q)
  | finf p, bool _ => bool p
  | bool _, finf q => bool (!q)
  | fnan, _ => bool false
  | _, fnan => bool false
  | _, _ => bool false

def ge : Value → Value → Value
  | int a, int b => bool (a ≥ b)
  | float m e, float n f => bool (!(floatLt m e n f))
  | int a, float n f => bool (!(floatLt a 0 n f))
  | float m e, int b => bool (!(floatLt m e b 0))
  | finf p, finf q => bool (p || !q)
  | finf p, float _ _ => bool p
  | float _ _, finf q => bool (!q)
  | finf p, int _ => bool p
  | int _, finf q => bool (!q)
  | finf p, bool _ => bool p
  | bool _, finf q => bool (!q)
  | fnan, _ => bool false
  | _, fnan => bool false
  | _, _ => bool false

def add : Value → Value → Value
  | int a, int b => int (a + b)
  | str a, str b => str (a ++ b)
  | list a, list b => list (a ++ b)
  | float m e, float n f => floatAdd m e n f
  | int a, float n f => floatAdd a 0 n f
  | float m e, int b => floatAdd m e b 0
  | fnan, _ => fnan
  | _, fnan => fnan
  | finf p, finf q => if p == q then finf p else fnan
  | finf p, float _ _ => finf p
  | float _ _, finf q => finf q
  | finf p, int _ => finf p
  | int _, finf q => finf q
  | _, _ => none

def sub : Value → Value → Value
  | int a, int b => int (a - b)
  | float m e, float n f => floatAdd m e (-n) f
  | int a, float n f => floatAdd a 0 (-n) f
  | float m e, int b => floatAdd m e (-b) 0
  | fnan, _ => fnan
  | _, fnan => fnan
  | finf p, finf q => if p != q then finf p else fnan
  | finf p, float _ _ => finf p
  | float _ _, finf q => finf (!q)
  | finf p, int _ => finf p
  | int _, finf q => finf (!q)
  | _, _ => none

def mul : Value → Value → Value
  | int a, int b => int (a * b)
  | float m e, float n f => floatMul m e n f
  | int a, float n f => floatMul a 0 n f
  | float m e, int b => floatMul m e b 0
  | fnan, _ => fnan
  | _, fnan => fnan
  | finf p, finf q => finf (p == q)
  | finf p, float m _ => if m == 0 then fnan else finf (p != (m < 0))
  | float m _, finf q => if m == 0 then fnan else finf (q != (m < 0))
  | finf p, int a => if a == 0 then fnan else finf (p != (a < 0))
  | int a, finf q => if a == 0 then fnan else finf (q != (a < 0))
  | _, _ => none

/-- Python's `//`: rounds toward negative infinity. -/
def floordiv : Value → Value → Value
  | int a, int b => if b == 0 then none else int (a.fdiv b)
  | _, _ => none

/-- Python's `%`: the sign of the divisor. -/
def mod : Value → Value → Value
  | int a, int b => if b == 0 then none else int (a.fmod b)
  | _, _ => none

/-- C's `/` on signed integers: truncates toward zero. -/
def truncdiv : Value → Value → Value
  | int a, int b => if b == 0 then none else int (a.tdiv b)
  | _, _ => none

/-- C's `%`: the sign of the dividend. -/
def truncmod : Value → Value → Value
  | int a, int b => if b == 0 then none else int (a.tmod b)
  | _, _ => none

/-- `isinstance(x, int)`: the law domain predicate for integer tiers. -/
def isInt : Value → Value
  | int _ => bool true
  | _ => bool false

def len : Value → Value
  | str cs => int cs.length
  | bytes bs => int bs.length
  | tuple xs => int xs.length
  | list xs => int xs.length
  | dict kvs => int (kvs.length / 2)
  | fset xs => int xs.length
  | _ => none

def neg : Value → Value
  | int a => int (-a)
  | float m e => float (-m) e
  | finf p => finf (!p)
  | fnan => fnan
  | _ => none

def not : Value → Value
  | bool b => bool (!b)
  | v => bool (!truthy v)

/-- `needle in haystack`: a substring of a string, a member of a
sequence, or a key of a dict. -/
def contains : Value → Value → Value
  | str cs, str sub => bool (isInfix cs sub)
  | list xs, v => bool (xs.any (fun x => truthy (eq x v)))
  | tuple xs, v => bool (xs.any (fun x => truthy (eq x v)))
  | fset xs, v => bool (xs.any (fun x => truthy (eq x v)))
  | dict kvs, v => bool (hasKey kvs v)
  | _, _ => bool false
where
  isInfix : List Char → List Char → Bool
    | [], sub => sub == []
    | c :: rest, sub => sub.isPrefixOf (c :: rest) || isInfix rest sub
  hasKey : List Value → Value → Bool
    | [], _ => false
    | k :: _v :: rest, needle => truthy (eq k needle) || hasKey rest needle
    | _, _ => false

/-- C integer conversion: wrap an integer to `bits` two's-complement bits. -/
def wrap (bits : Nat) (signed : Bool) : Value → Value
  | Value.int i =>
    let m := Int.emod i ((2 : Int) ^ bits)
    if signed && m ≥ (2 : Int) ^ (bits - 1) then Value.int (m - (2 : Int) ^ bits)
    else Value.int m
  | v => v


/-! ## Posix paths: the modeled `Path` object -/

/-- Split a char sequence on `sep`. -/
def pathSplitGo (sep : Char) (acc : List Char) : List Char → List (List Char)
  | [] => [acc.reverse]
  | c :: rest =>
    if c = sep then acc.reverse :: pathSplitGo sep [] rest
    else pathSplitGo sep (c :: acc) rest

/-- Whether a path is absolute. -/
def pathIsRootCs : List Char → Bool
  | '/' :: _ => true
  | _ => false

/-- Normalize components: drop empties and `.`, resolve `..` where possible. -/
def pathNormCs (root : Bool) (acc : List (List Char)) : List (List Char) → List (List Char)
  | [] => acc.reverse
  | p :: rest =>
    if p = [] then pathNormCs root acc rest
    else if p = ['.'] then pathNormCs root acc rest
    else if p = ['.', '.'] then
      match acc with
      | _ :: tail => pathNormCs root tail rest
      | [] =>
        if root then pathNormCs root acc rest
        else pathNormCs root (['.', '.'] :: acc) rest
    else pathNormCs root (p :: acc) rest

/-- The normalized components of a path. -/
def pathPartsCs (cs : List Char) : List (List Char) :=
  pathNormCs (pathIsRootCs cs) [] (pathSplitGo '/' [] cs)

/-- Join normalized components back into a path. -/
def pathJoinCs (root : Bool) (parts : List (List Char)) : List Char :=
  let body := String.intercalate "/" (parts.map String.ofList)
  if root then '/' :: body.toList else if parts = [] then ['.'] else body.toList

/-- A `Path` object holding one normalized posix path. -/
def pathOf (s : String) : Value :=
  let cs := s.toList
  object "Path" [str (pathJoinCs (pathIsRootCs cs) (pathPartsCs cs))]

/-- The path string of a `Path` object. -/
def pathString : Value → Option String
  | object "Path" [str cs] => some (String.ofList cs)
  | _ => Option.none

/-- A string for `Path / x`, where `x` is a string or another path. -/
def pathText : Value → Option String
  | str cs => some (String.ofList cs)
  | v => pathString v

/-- `Path(a) / b`: an absolute `b` replaces `a`, like `pathlib`. -/
def pathJoinText (a b : List Char) : List Char :=
  if pathIsRootCs b then b else a ++ '/' :: b

/-- `Path(...)`: the normalized object, or the `TypeError` Python raises. -/
def pathNew (v : Value) : Outcome :=
  match v with
  | str cs => .ok (pathOf (String.ofList cs))
  | _ => .exc (.typeError "Path(...) expects a string")

/-- The name of the last component. -/
def pathNameCs (cs : List Char) : List Char :=
  match (pathPartsCs cs).reverse with
  | last :: _ => last
  | [] => []

/-- The `'.x'` segments of a name, like `PurePath.suffixes`. -/
def pathSuffixesCs (name : List Char) : List (List Char) :=
  let parts := pathSplitGo '.' [] name
  let rest := match parts with
    | [] :: _ :: tail => tail
    | _ :: tail => tail
    | [] => []
  rest.map (fun part => '.' :: part)

/-- The suffix of the last component (`.tar` in `a.tar.gz`). -/
def pathSuffixCs (cs : List Char) : List Char :=
  match (pathSuffixesCs (pathNameCs cs)).reverse with
  | last :: _ => last
  | [] => []

/-- The last component without its suffix. -/
def pathStemCs (cs : List Char) : List Char :=
  let name := pathNameCs cs
  name.take (name.length - (pathSuffixCs cs).length)

/-- Every strict prefix of a component list, shortest first. -/
def pathPrefixes : List (List Char) → List (List Char) → List (List (List Char))
  | [], _ => []
  | p :: rest, acc => acc :: pathPrefixes rest (acc ++ [p])

/-- `p.parents`: the ancestor paths, innermost first. -/
def pathParents (cs : List Char) : Value :=
  let root := pathIsRootCs cs
  tuple ((pathPrefixes (pathPartsCs cs) []).reverse.map
    (fun ps => object "Path" [str (pathJoinCs root ps)]))

/-- The parent path, or the path itself at the root. -/
def pathParentCs (cs : List Char) : List Char :=
  let root := pathIsRootCs cs
  match pathPartsCs cs with
  | [] => pathJoinCs root []
  | parts => pathJoinCs root parts.dropLast

/-- `Path` properties (`p.name`, `p.parent`, ...), answering `none` for
unknown attributes as the documented default. -/
def pathProperty (cs : List Char) (name : String) : Value :=
  match name with
  | "name" => str (pathNameCs cs)
  | "suffix" => str (pathSuffixCs cs)
  | "suffixes" => tuple ((pathSuffixesCs (pathNameCs cs)).map (fun x => str x))
  | "stem" => str (pathStemCs cs)
  | "parent" => pathOf (String.ofList (pathParentCs cs))
  | "parents" => pathParents cs
  | "parts" =>
    tuple (((if pathIsRootCs cs then [['/']] else []) ++ pathPartsCs cs).map (fun x => str x))
  | "anchor" => str (if pathIsRootCs cs then ['/'] else [])
  | "drive" => str []
  | "root" => str (if pathIsRootCs cs then ['/'] else [])
  | _ => none

/-- `p.as_posix()`. -/
def pathAsPosix : Value → Outcome
  | v =>
    match pathString v with
    | some s => .ok (str s.toList)
    | Option.none => .exc (.typeError "as_posix() on a non-path")

/-- `p.is_absolute()`. -/
def pathIsAbsolute : Value → Outcome
  | v =>
    match pathString v with
    | some s => .ok (bool (pathIsRootCs s.toList))
    | Option.none => .exc (.typeError "is_absolute() on a non-path")

/-- `p.joinpath(other)` / `p / other`. -/
def pathJoinpath (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b => .ok (pathOf (String.ofList (pathJoinText a.toList b.toList)))
  | _, _ => .exc (.typeError "joinpath() expects a string or a path")

/-- `p.with_name(new)`. -/
def pathWithName (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b =>
    match (pathPartsCs a.toList).dropLast with
    | [] => .ok (pathOf b)
    | parts =>
      .ok (pathOf (String.ofList (pathJoinCs (pathIsRootCs a.toList) (parts ++ [b.toList]))))
  | _, _ => .exc (.typeError "with_name() expects a string or a path")

/-- `p.with_suffix(suffix)`. -/
def pathWithSuffix (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b =>
    let stem := pathStemCs a.toList
    match (pathPartsCs a.toList).dropLast with
    | [] => .ok (pathOf (String.ofList (stem ++ b.toList)))
    | parts =>
      .ok (pathOf (String.ofList
        (pathJoinCs (pathIsRootCs a.toList) (parts ++ [stem ++ b.toList]))))
  | _, _ => .exc (.typeError "with_suffix() expects a string")

/-- `p.with_stem(new)`: the last component with its stem replaced. -/
def pathWithStem (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b =>
    let stem := pathStemCs a.toList
    let suffix := pathSuffixCs a.toList
    match (pathPartsCs a.toList).dropLast with
    | [] => .ok (pathOf (String.ofList (b.toList ++ suffix)))
    | parts =>
      .ok (pathOf (String.ofList
        (pathJoinCs (pathIsRootCs a.toList) (parts ++ [b.toList ++ suffix]))))
  | _, _ => .exc (.typeError "with_stem() expects a string")

/-- `p.is_relative_to(other)`. -/
def pathIsRelativeTo (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b =>
    let pa := pathPartsCs a.toList
    let pb := pathPartsCs b.toList
    let sameRoot := pathIsRootCs a.toList == pathIsRootCs b.toList
    .ok (bool (sameRoot && (pb.isPrefixOf pa)))
  | _, _ => .exc (.typeError "is_relative_to() expects a string or a path")

/-- `p.relative_to(other)`, or the `ValueError` Python raises. -/
def pathRelativeTo (v other : Value) : Outcome :=
  match pathString v, pathText other with
  | some a, some b =>
    let pa := pathPartsCs a.toList
    let pb := pathPartsCs b.toList
    let sameRoot := pathIsRootCs a.toList == pathIsRootCs b.toList
    if sameRoot && pb.isPrefixOf pa then
      .ok (pathOf (String.ofList (pathJoinCs false (pa.drop pb.length))))
    else .exc (.valueError s!"{a} is not in the subpath of {b}")
  | _, _ => .exc (.typeError "relative_to() expects a string or a path")

end Value

-- Structural equality that the kernel reduces: the derived `BEq` instance
-- does not reduce under `decide`, so proofs that compare two concrete values
-- use this one instead.

mutual
/-- Structural equality is reflexive, so proofs can close `beq x x = true`. -/
theorem Value.beq_refl : ∀ v : Value, Value.beq v v = true
  | .none => rfl
  | .bool _ => by simp [Value.beq]
  | .int _ => by simp [Value.beq]
  | .str _ => by simp [Value.beq]
  | .bytes _ => by simp [Value.beq]
  | .tuple xs => by simpa [Value.beq] using beqList_refl xs
  | .list xs => by simpa [Value.beq] using beqList_refl xs
  | .dict xs => by simpa [Value.beq] using beqList_refl xs
  | .fset xs => by simpa [Value.beq] using beqList_refl xs
  | .float _ _ => by simp [Value.beq]
  | .finf _ => by simp [Value.beq]
  | .fnan => rfl
  | .object cls fields => by simpa [Value.beq, beq_self_eq_true cls] using beqList_refl fields
theorem beqList_refl : ∀ xs : List Value, Value.beqList xs xs = true
  | [] => rfl
  | x :: xs => by simp [Value.beqList, Value.beq_refl x, beqList_refl xs]
end


namespace Value

/-- Python `d[k]` over the modeled dict (an ordered pair list). -/
def dictGet : List Value → Value → Value
  | [], _ => none
  | k :: v :: rest, key => if Value.beq k key then v else dictGet rest key
  | _, _ => none

/-- Python item read over the modeled values. Kinds without an item model
answer `none` (the documented default). -/
def listItem (xs : List Value) (i : Int) : Value :=
  if i < 0 then none
  else
    let n := i.toNat
    if h : n < xs.length then xs.get ⟨n, h⟩ else none

def getItem : Value → Value → Value
  | list xs, int i => listItem xs i
  | tuple xs, int i => listItem xs i
  | dict kvs, key => dictGet kvs key
  | _, _ => none

/-- Python `d[k] = v` over the modeled dict (an ordered pair list). -/
def dictSet : List Value → Value → Value → List Value
  | [], key, value => [key, value]
  | k :: v :: rest, key, value =>
    if Value.beq k key then k :: value :: rest
    else k :: v :: dictSet rest key value
  | _, _, _ => []


/-- Python attribute write, rebinding the object. -/
def setAttr (v name : Value) : Value → Value
  | object cls fields => object cls (dictSet fields name v)
  | _ => none

/-- Python item assignment over the modeled values. Out-of-range indexes and
kinds without an item model answer `none` (the documented default). -/
def setItem : Value → Value → Value → Value
  | list xs, int i, v =>
    if i < 0 then none
    else
      let n := i.toNat
      if n < xs.length then list (xs.set n v) else none
  | dict kvs, key, v => dict (dictSet kvs key v)
  | _, _, _ => none

/-- Python true division: integers divide into a binary64 float, a
`Path` joined with a string stays a path, other kinds answer `none`. -/
def trueDiv : Value → Value → Value
  | int a, int b => if b = 0 then float 0 0 else roundToFloat a b
  | v, w =>
    match pathString v, pathText w with
    | some a, some b => pathOf (String.ofList (pathJoinText a.toList b.toList))
    | _, _ => none

/-- Python `d.get(k, default)` over the modeled dict. -/
def dictGetOr : List Value → Value → Value → Value
  | [], _, default => default
  | k :: v :: rest, key, default => if Value.beq k key then v else dictGetOr rest key default
  | _, _, default => default

/-- Leading whitespace trimmed. -/
def stripLeftChars : List Char → List Char
  | c :: rest => if c.isWhitespace then stripLeftChars rest else c :: rest
  | [] => []

/-- Trailing whitespace trimmed. -/
def stripRightChars (cs : List Char) : List Char := (stripLeftChars cs.reverse).reverse

/-- Python `s.strip()`. -/
def strStrip : Value → Outcome
  | str cs => .ok (str (stripRightChars (stripLeftChars cs)))
  | _ => .exc (.typeError "strip() expects a string")

/-- Python `s.lower()`. -/
def strLower : Value → Outcome
  | str cs => .ok (str (cs.map Char.toLower))
  | _ => .exc (.typeError "lower() expects a string")

/-- Python `s.upper()`. -/
def strUpper : Value → Outcome
  | str cs => .ok (str (cs.map Char.toUpper))
  | _ => .exc (.typeError "upper() expects a string")

/-- Python `s.startswith(prefix)`. -/
def strStartsWith : Value → Value → Outcome
  | str cs, str pre => .ok (bool (pre.isPrefixOf cs))
  | _, _ => .exc (.typeError "startswith() expects strings")

/-- Python `s.endswith(suffix)`. -/
def strEndsWith : Value → Value → Outcome
  | str cs, str suffix => .ok (bool (suffix.reverse.isPrefixOf cs.reverse))
  | _, _ => .exc (.typeError "endswith() expects strings")

/-- Python attribute read: for a `Path` the path property, else the
field, else `none` as the documented default. -/
def getAttr (v : Value) (name : String) : Value :=
  match v with
  | object "Path" [str cs] => pathProperty cs name
  | object _ fields => dictGet fields (str name.toList)
  | _ => none

end Value

/-- The class of a Python exception, as a number (its constructor). -/
def PyExc.tag : PyExc → Nat
  | typeError _ => 0
  | valueError _ => 1
  | indexError _ => 2
  | keyError _ => 3
  | zeroDivisionError _ => 4
  | recursionError _ => 5
  | attributeError _ => 6

/-- The message of a Python exception. -/
def PyExc.message : PyExc → String
  | typeError m => m
  | valueError m => m
  | indexError m => m
  | keyError m => m
  | zeroDivisionError m => m
  | recursionError m => m
  | attributeError m => m

/-- The same answer, compared the way `diff` compares by default: a value
structurally, an error by its class, an exhausted run as itself. -/
def Outcome.same : Outcome → Outcome → Bool
  | ok a, ok b => Value.beq a b
  | exc a, exc b => a.tag == b.tag
  | exhausted, exhausted => true
  | _, _ => false

/-- The value a `return` without an expression gives. -/
def Outcome.unit : Outcome := .ok .none

/-- Runs `body` for each item of a list, threading the result; stops at the
first exception. -/
def forLoop (items : List Value) (body : Value → Outcome) : Outcome :=
  match items with
  | [] => .ok .none
  | x :: rest =>
    match body x with
    | .ok _ => forLoop rest body
    | .exc e => .exc e
    | .exhausted => .exhausted

namespace Value

/-- Truthiness as a boolean value (Python `bool`). -/
def truthyOf (v : Value) : Value := bool (truthy v)

/-- Python `float` over the modeled scalars; other kinds answer `none`
(the documented default, like item assignment). -/
def floatOf : Value → Value
  | int n => mkFloat n 0
  | float m e => mkFloat m e
  | bool b => mkFloat (if b then 1 else 0) 0
  | _ => none

/-- The larger of two integer values (Python `max` over the modeled ints). -/
def intMax : Value → Value → Value
  | int a, int b => int (if a <= b then b else a)
  | a, b => if truthy a then a else b

/-- The smaller of two integer values (Python `min` over the modeled ints). -/
def intMin : Value → Value → Value
  | int a, int b => int (if a <= b then a else b)
  | a, b => if truthy a then b else a


/-- Iteration order of a value in a comprehension (dict yields keys). -/
def dictKeys : List Value → List Value
  | k :: _v :: rest => k :: dictKeys rest
  | _ => []

/-- Iteration order of a value in a comprehension. -/
def iterList : Value → List Value
  | .list xs => xs
  | .tuple xs => xs
  | .fset xs => xs
  | .str cs => cs.map (fun c => Value.str [c])
  | .dict kvs => dictKeys kvs
  | _ => []

/-- Map over a list, keeping every result (comprehension body). -/
def compMap (f : Value → Value) : List Value → List Value
  | [] => []
  | x :: xs => f x :: compMap f xs

/-- Concatenate the results of `f` over a list (nested generators). -/
def compFlatMap (f : Value → List Value) : List Value → List Value
  | [] => []
  | x :: xs => f x ++ compFlatMap f xs

/-- Keep the items satisfying `p` (`if` clauses of a comprehension). -/
def compFilter (p : Value → Bool) : List Value → List Value
  | [] => []
  | x :: xs => if p x then x :: compFilter p xs else compFilter p xs

/-- Flatten a list of `(key, value)` tuples into the dict pair layout. -/
def pairsToKvs : List Value → List Value
  | [] => []
  | .tuple [k, v] :: rest => k :: v :: pairsToKvs rest
  | _ :: rest => pairsToKvs rest

end Value

end Testme
