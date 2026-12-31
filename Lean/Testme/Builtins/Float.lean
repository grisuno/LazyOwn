import Testme.Value

namespace Testme

namespace Value

/-- Strip trailing zeros of the mantissa: `m * 2^e` with `m` odd (or zero),
so numerically equal finite floats are syntactically equal. -/
def normFuel : Nat → Int → Int → Value
  | 0, m, e => float m e
  | fuel + 1, m, e =>
    if m != 0 && m % 2 == 0 then normFuel fuel (m / 2) (e + 1) else float m e

/-- The finite float `m * 2^e` in canonical form (`-0.0` is `0.0`: the sign
of zero is not modeled). -/
def mkFloat (m e : Int) : Value :=
  if m = 0 then float 0 0 else normFuel m.natAbs m e

/-- Raise `k` while `d * 2^(k+1) ≤ n` still holds. -/
def raiseRatioExp (n d : Nat) : Nat → Nat → Nat
  | k, 0 => k
  | k, fuel + 1 =>
    if d * 2 ^ (k + 1) ≤ n then raiseRatioExp n d (k + 1) fuel else k

/-- Lower `k` while `d * 2^k > n` still holds. -/
def lowerRatioExp (n d : Nat) : Nat → Nat → Nat
  | k, 0 => k
  | k, fuel + 1 =>
    if k > 0 && d * 2 ^ k > n then lowerRatioExp n d (k - 1) fuel else k

/-- Smallest `j` with `n * 2^j ≥ d` (for `0 < n < d`). -/
def smallExp (n d : Nat) : Nat :=
  let j0 := Nat.log2 d - Nat.log2 n
  let j := if n * 2 ^ j0 ≥ d then j0 else j0 + 1
  if j > 0 && n * 2 ^ (j - 1) ≥ d then j - 1 else j

/-- `floor(log2(n / d))` for `0 < n` and `0 < d`. -/
def ratioExp (n d : Nat) : Int :=
  if n ≥ d then
    let k0 := Nat.log2 n - Nat.log2 d
    (lowerRatioExp n d (raiseRatioExp n d k0 2) 2 : Int)
  else
    -(smallExp n d : Int)

/-- `n / d` rounded to the nearest integer, ties to even (`d > 0`). -/
def roundHalfEven (n d : Nat) : Nat :=
  let q := n / d
  let r := n % d
  if 2 * r > d then q + 1
  else if 2 * r < d then q
  else if q % 2 = 0 then q else q + 1

/-- The binary64 value of the exact rational `num / den` (`den > 0`):
round-half-even to 53 significant bits, subnormals down to `2^-1074`,
overflow to infinity. This is the specification of Python's float
rounding, implemented over `Int` so it reduces in the kernel. -/
def roundToFloat (num den : Int) : Value :=
  if num = 0 then float 0 0
  else
    let sign := num < 0
    let n := num.natAbs
    let d := den.natAbs
    let k := ratioExp n d
    if k ≥ -1022 then
      let n2 := if k ≤ 52 then n * 2 ^ (52 - k).toNat else n
      let d2 := if k ≤ 52 then d else d * 2 ^ (k - 52).toNat
      let q := roundHalfEven n2 d2
      let qk := if q ≥ 2 ^ 53 then (q / 2, k + 1) else (q, k)
      if qk.2 > 1023 then finf (!sign)
      else
        let v := mkFloat (qk.1 : Int) (qk.2 - 52)
        if sign then negFloat v else v
    else
      let q := roundHalfEven (n * 2 ^ 1074) d
      if q = 0 then float 0 0
      else
        let v := mkFloat (q : Int) (-1074)
        if sign then negFloat v else v
where
  /-- Negation over the float constructors (canonical form preserved). -/
  negFloat : Value → Value
    | float m e => float (-m) e
    | finf p => finf (!p)
    | _ => fnan

/-- Exact addition of two finite floats, rounded once. -/
def floatAdd (am : Int) (ae : Int) (bm : Int) (be : Int) : Value :=
  if am = 0 then mkFloat bm be
  else if bm = 0 then mkFloat am ae
  else
    let e := min ae be
    let s := am * 2 ^ (ae - e).toNat + bm * 2 ^ (be - e).toNat
    if e ≥ 0 then roundToFloat (s * 2 ^ e.toNat) 1
    else roundToFloat s (2 ^ (-e).toNat)

/-- Exact multiplication of two finite floats, rounded once. -/
def floatMul (am : Int) (ae : Int) (bm : Int) (be : Int) : Value :=
  if ae + be ≥ 0 then roundToFloat ((am * bm) * 2 ^ (ae + be).toNat) 1
  else roundToFloat (am * bm) (2 ^ (-(ae + be)).toNat)

/-- Exact comparison of two finite floats. -/
def floatLt (am : Int) (ae : Int) (bm : Int) (be : Int) : Bool :=
  let e := min ae be
  am * 2 ^ (ae - e).toNat < bm * 2 ^ (be - e).toNat

end Value

end Testme
