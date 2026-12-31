namespace Testme

/-- Python values in the pure subset. `dict` stores a flat alternating
key/value sequence so it stays a first-order inductive. -/
inductive Value where
  | none
  | bool (b : Bool)
  | int (i : Int)
  | str (cs : List Char)
  | bytes (bs : List UInt8)
  | tuple (xs : List Value)
  | list (xs : List Value)
  | dict (kvs : List Value)
  | fset (xs : List Value)
  | float (m e : Int)
  | finf (positive : Bool)
  | fnan
  | object (cls : String) (fields : List Value)
deriving Repr, Inhabited, BEq

inductive PyExc where
  | typeError (msg : String)
  | valueError (msg : String)
  | indexError (msg : String)
  | keyError (msg : String)
  | zeroDivisionError (msg : String)
  | recursionError (msg : String)
  | attributeError (msg : String)
deriving Repr, Inhabited, BEq

inductive Outcome where
  | ok (v : Value)
  | exc (e : PyExc)
  | exhausted
deriving Repr, Inhabited, BEq

def Outcome.bind (self : Outcome) (f : Value → Outcome) : Outcome :=
  match self with
  | .ok v => f v
  | .exc e => .exc e
  | .exhausted => .exhausted

end Testme
