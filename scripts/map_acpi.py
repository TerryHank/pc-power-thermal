#!/usr/bin/env python3
"""Index candidate thermal and fan methods in local iASL DSL. Never executes AML."""
import argparse
from pathlib import Path
import re
from probe import save

DECL = re.compile(r"\b(Device|Scope|ThermalZone|Method)\s*\(\s*([\\^.\w]+)[^)]*\)\s*\{", re.I)
TOKENS = re.compile(DECL.pattern+r"|([{}])",re.I)
TERM = re.compile(r"\b(?:_FIF|_FPS|_FSL|_FST|_TMP|_PSV|_CRT|_HOT|_AC\d|PAT\d|_PSR|_BST|_BIX|_BIF|_PPC|_TPC|PPCC|TDPL|STDP|GDDV|ODVP|ODV[0-9]|GTUB|STUB|GPFM|SPFM|SODP|GODP|GCVA|GADI|GPCI|GPDV|GCPL|SPLV|PECI|RDER|WTER|ECWT|ECRD|[GS]FN\w|GTMP|[RWSG]FAN|WM\w\w|WQ\w\w|_WDG|_WED|[A-Z0-9_]*FAN[A-Z0-9_]*|[A-Z0-9_]*PWM[A-Z0-9_]*)\b",re.I)
CALL = re.compile(r"(?<!\w)([\\^.\w]+)\s*\(")
BUILTIN = set("Store Return If Else While Switch Case Index DerefOf RefOf LEqual LNotEqual LAnd LOr Not And Or Add Subtract ShiftLeft ShiftRight Multiply Divide CreateByteField CreateWordField CreateDWordField CreateQWordField CreateField Name SizeOf Buffer Package Local0 ToInteger ToString Concatenate CondRefOf ObjectType Notify Sleep Debug".upper().split())
HINTS = {
    "fan": r"\b_F(IF|PS|SL|ST)\b|FAN|PWM|\b[GS]FN\w\b",
    "thermal": r"_TMP|_PSV|_CRT|_HOT|_AC\d|PAT\d|GTMP|TEMP|\bSEN\w\b|PECI",
    "power": r"PPCC|TDPL|STDP|GDDV|ODV|GODP|SODP|GTUB|STUB|GPFM|SPFM|GPCI|GCVA|GADI|GPDV|GCPL|SPLV|_PSR|_BST|_BIX|_BIF|_PPC|_TPC",
    "wmi": r"\bWM\w\w\b|\bWQ\w\w\b|_WDG|_WED",
    "ec": r"\bH_EC\b|EmbeddedControl|\b(ECRD|ECWT|RDER|WTER)\b",
}


def stripped(source):
    # Preserve offsets and line numbers. String literals (including debug text) are data.
    return re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"',
                  lambda m: re.sub(r"[^\n]"," ",m.group()),source,flags=re.S)


def index(source):
    clean=stripped(source)
    depth=0
    scopes=[]
    methods=[]
    for match in TOKENS.finditer(clean):
        kind,name,brace=match.groups()
        if kind:
            depth+=1
            scopes.append((depth,kind.lower(),name,match.start(),match.end()))
        elif brace=="{":
            depth+=1
        else:
            if scopes and scopes[-1][0]==depth:
                _,kind,name,start,body_start=scopes.pop()
                if kind=="method":
                    body=clean[body_start:match.start()]
                    if TERM.search(name+" "+body):
                        context=" / ".join([s[2] for s in scopes]+[name])
                        calls=sorted({v for v in CALL.findall(body) if v.upper() not in BUILTIN})
                        hints=[k for k,expr in HINTS.items() if re.search(expr,context+" "+body,re.I)]
                        effects=[]
                        if re.search(r"\b(?:ECWT|WTER|ECCC|[SW]FAN|SODP|SPLV|_FSL)\b",body,re.I):
                            effects.append("possible control path")
                        if re.search(r"\b(?:Store|CopyObject)\s*\([^,\n]*,\s*(?!Local\d\b|Arg\d\b)[\\^_A-Z]",body):
                            effects.append("inspect store destination")
                        if re.search(r"\b(?:Notify|HSMI|SMI\w*)\s*\(",body,re.I):
                            effects.append("notify or firmware call")
                        if not body.strip() or re.fullmatch(r"\s*ADBG\s*\(\s*\)\s*",body):
                            effects.append("possibly empty or debug only")
                        methods.append({"path_hint":context, "line":source.count("\n",0,start)+1,
                                        "tags":hints, "calls":calls, "review":effects})
            depth-=1
            if depth<0:
                raise ValueError("Unbalanced DSL braces")
    if depth or scopes:
        raise ValueError("Incomplete DSL; check iASL output")
    return sorted(methods,key=lambda x:x["line"])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("files",nargs="+",type=Path)
    p.add_argument("--out")
    a=p.parse_args()
    try:
        data=[]
        for f in a.files:
            if f.stat().st_size>32*1024*1024:
                raise ValueError("Split very large DSL input by complete definition block")
            data.append({"file":f.name,"candidates":index(f.read_text(encoding="utf-8-sig",errors="replace"))})
        save({"scope":"source index, not a callable interface or safety classification","inputs":data},a.out)
    except (ValueError,OSError) as e:
        p.error(str(e))


if __name__=="__main__":
    main()
