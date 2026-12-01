"""Canonical relation order and bounded symbolic expressions for perception rewards."""

import ast
import re

import sympy as sp


ORDER = ['Angle','ArcMeasure','ArcLength','Area','CongruentAngle','CongruentLength',
         'Length','Parallel','Perpendicular','PointLiesOnCircle','PointLiesOnLine','Tangent']

# These conservative per-expression limits keep eager exact arithmetic small
# enough to remain in the reward process without changing ordinary geometry.
_MAX_EXACT_BITS = 4096
_MAX_ARITHMETIC_WORK = 2_000_000


class _BoundedValue:
    def __init__(self, value, numerator_bits, denominator_bits, denominator_one=True):
        self.value = value
        self.numerator_bits = numerator_bits
        self.denominator_bits = denominator_bits
        self.denominator_one = denominator_one

    @property
    def width(self):
        return self.numerator_bits + self.denominator_bits

    @property
    def unit(self):
        return self.value in (sp.Integer(-1), sp.Integer(1))


class _ArithmeticBudget:
    def __init__(self):
        self.work = 0

    def approve(self, numerator_bits, denominator_bits, work):
        if max(numerator_bits, denominator_bits) > _MAX_EXACT_BITS:
            raise ValueError('expression_magnitude_budget')
        self.work += work
        if self.work > _MAX_ARITHMETIC_WORK:
            raise ValueError('expression_arithmetic_budget')


def _product_bits(left_bits, left_one, right_bits, right_one):
    if left_one:
        return right_bits
    if right_one:
        return left_bits
    return left_bits + right_bits


def expression(raw):
    if not isinstance(raw,str) or len(raw)>160: raise ValueError('expression_length')
    s=raw.strip().replace('^','**').replace(r'\pi','pi')
    for _ in range(4):
        s=re.sub(r'\\frac\{([^{}]+)\}\{([^{}]+)\}',r'((\1)/(\2))',s)
        s=re.sub(r'\\sqrt\{([^{}]+)\}',r'sqrt(\1)',s)
    s=re.sub(r'(?<=\d)(?=[A-Za-z(])|(?<=\))(?=[A-Za-z(])','*',s)
    if not re.fullmatch(r'[A-Za-z0-9_+*/(). \-]+',s):raise ValueError('expression_outside_whitelist')
    tree=ast.parse(s,mode='eval')
    if len(list(ast.walk(tree)))>70:raise ValueError('expression_complexity')
    budget = _ArithmeticBudget()
    def build(n):
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):
            if abs(n.value)>10**12:raise ValueError('constant_bound')
            value=sp.Rational(str(n.value));numerator,denominator=value.as_numer_denom()
            numerator_bits=max(1,int(abs(numerator)).bit_length())
            denominator_bits=max(1,int(denominator).bit_length())
            budget.approve(numerator_bits,denominator_bits,numerator_bits+denominator_bits)
            return _BoundedValue(value,numerator_bits,denominator_bits,denominator==1)
        if isinstance(n,ast.Name) and re.fullmatch('[a-z][a-z0-9_]{0,15}',n.id):
            if n.id in {'nan','inf','infinity','oo','zoo'}:raise ValueError('reserved_nonfinite_name')
            value=sp.pi if n.id=='pi' else sp.Symbol(n.id,real=True)
            return _BoundedValue(value,1,1)
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.UAdd,ast.USub)):
            v=build(n.operand)
            budget.approve(v.numerator_bits,v.denominator_bits,v.width)
            value=-v.value if isinstance(n.op,ast.USub) else v.value
            return _BoundedValue(value,v.numerator_bits,v.denominator_bits,v.denominator_one)
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='sqrt' and len(n.args)==1 and not n.keywords:
            v=build(n.args[0])
            budget.approve(v.numerator_bits,v.denominator_bits,v.width**2)
            return _BoundedValue(sp.sqrt(v.value),v.numerator_bits,v.denominator_bits,v.denominator_one)
        if isinstance(n,ast.BinOp):
            a,b=build(n.left),build(n.right)
            if isinstance(n.op,(ast.Add,ast.Sub)):
                if a.denominator_one and b.denominator_one:
                    numerator_bits=max(a.numerator_bits,b.numerator_bits)+1
                    denominator_bits=1
                else:
                    numerator_bits=max(a.numerator_bits+b.denominator_bits,
                                       b.numerator_bits+a.denominator_bits)+1
                    denominator_bits=_product_bits(a.denominator_bits,a.denominator_one,
                                                   b.denominator_bits,b.denominator_one)
                budget.approve(numerator_bits,denominator_bits,a.width+b.width+numerator_bits+denominator_bits)
                value=a.value+b.value if isinstance(n.op,ast.Add) else a.value-b.value
                return _BoundedValue(value,numerator_bits,denominator_bits,
                                     a.denominator_one and b.denominator_one)
            if isinstance(n.op,ast.Mult):
                numerator_bits=a.numerator_bits+b.numerator_bits
                denominator_bits=_product_bits(a.denominator_bits,a.denominator_one,
                                               b.denominator_bits,b.denominator_one)
                budget.approve(numerator_bits,denominator_bits,a.width*b.width)
                return _BoundedValue(a.value*b.value,numerator_bits,denominator_bits,
                                     a.denominator_one and b.denominator_one)
            if isinstance(n.op,ast.Div) and b.value!=0:
                numerator_bits=_product_bits(a.numerator_bits,False,b.denominator_bits,b.denominator_one)
                denominator_bits=_product_bits(a.denominator_bits,a.denominator_one,b.numerator_bits,b.unit)
                budget.approve(numerator_bits,denominator_bits,a.width*b.width)
                return _BoundedValue(a.value/b.value,numerator_bits,denominator_bits,
                                     a.denominator_one and b.unit)
            if isinstance(n.op,ast.Pow) and b.value.is_Integer:
                exponent=int(b.value)
                if abs(exponent)<=8:
                    if exponent==0:
                        numerator_bits=denominator_bits=1
                        denominator_one=True
                    elif exponent>0:
                        numerator_bits=a.numerator_bits*exponent
                        denominator_one=a.denominator_one
                        denominator_bits=1 if denominator_one else a.denominator_bits*exponent
                    else:
                        numerator_bits=1 if a.denominator_one else a.denominator_bits*-exponent
                        denominator_one=a.unit
                        denominator_bits=1 if denominator_one else a.numerator_bits*-exponent
                    budget.approve(numerator_bits,denominator_bits,max(1,abs(exponent))*a.width**2)
                    return _BoundedValue(a.value**exponent,numerator_bits,denominator_bits,denominator_one)
        raise ValueError('expression_ast_rejected')
    v=build(tree.body).value
    if v.has(sp.zoo,sp.oo,-sp.oo,sp.nan) or v.is_real is False:raise ValueError('nonfinite_or_nonreal')
    return sp.sstr(v),not bool(v.free_symbols),v
