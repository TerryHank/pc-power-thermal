#!/usr/bin/env python3
"""Offline decoder for the Intel DPTF v2 KEYS/ITMT subset. No firmware or driver writes."""
import argparse
import hashlib
import lzma
from pathlib import Path
import re
import struct
from probe import save

MAX_INPUT=32 * 1024 * 1024
MAX_VAULT=8 * 1024 * 1024
MAX_STREAMS=32


def records(data):
    if len(data)<148 or data[:4]!=bytes.fromhex("e51f9400") or data[7]!=2 or data[144:148]!=b"KEYS":
        raise ValueError("Expected a v2 KEYS repository with a 148-byte header")
    size=struct.unpack_from("<I",data,140)[0]
    if size>MAX_VAULT or size+148>len(data):
        raise ValueError("Invalid vault size")
    payload=data[148:148+size]
    if hashlib.sha256(payload).digest()!=data[108:140]:
        raise ValueError("Vault check failed")
    i=0
    seen=set()
    while i<len(payload):
        if len(payload)-i<10:
            raise ValueError("Truncated record")
        sig,flags,n=struct.unpack_from("<HII",payload,i)
        i+=10
        if sig!=0xa0d8 or n<2 or i+n+8>len(payload) or payload[i+n-1]!=0:
            raise ValueError("Invalid key")
        key=payload[i:i+n-1].decode("ascii").lower()
        if key in seen:
            raise ValueError("Duplicate key")
        seen.add(key)
        i+=n
        kind,size=struct.unpack_from("<II",payload,i)
        i+=8
        if i+size>len(payload):
            raise ValueError("Truncated value")
        if kind==7 and key.startswith("/shared/") and "/itmt" in key:
            yield key,payload[i:i+size]
        i+=size


def rows(data):
    pos=0
    def read(expected):
        nonlocal pos
        if pos+12>len(data):
            raise ValueError("Truncated ITMT field")
        kind,value=struct.unpack_from("<IQ",data,pos)
        pos+=12
        if kind!=expected:
            raise ValueError("Unexpected type for ITMT field")
        if kind==8:
            if not 0<value<=256 or pos+value>len(data) or data[pos+value-1]!=0:
                raise ValueError("Invalid ITMT string")
            raw=data[pos:pos+value-1].decode("ascii")
            pos+=value
            return raw
        return value
    version=read(4)
    if version!=2:
        raise ValueError("Only ITMT v2 is supported")
    result=[]
    while pos<len(data):
        vals=[read(t) for t in (8,4,8,8,8,4,8,4,4)]
        def watts(x):
            return int(x)/1000 if x.isdecimal() else None
        result.append(dict(sensor=vals[0],target_c=(vals[1]-2732)/10,
                           min_w=watts(vals[2]),max_w=watts(vals[3]),
                           sustained_pl2_w=watts(vals[4]),sustained_pl2_s=vals[5],
                           participant=vals[6],domain=vals[7],flags=vals[8]))
    return result


def decode(data):
    if not data or len(data)>MAX_INPUT:
        raise ValueError("Unexpected input size")
    is_aml=data[:4] in (b"SSDT",b"DSDT")
    if is_aml and (len(data)<36 or struct.unpack_from("<I",data,4)[0]!=len(data) or sum(data)%256):
        raise ValueError("ACPI length/checksum mismatch")
    if not is_aml and data[:2]!=b"\xe5\x1f":
        raise ValueError("Use a raw v2 vault or one exported DSDT/SSDT")
    variants=[]
    skipped=[]
    candidates=[0] if not is_aml else []
    if is_aml:
        for match in re.finditer(rb"\x5d\x00\x00",data):
            if len(candidates)>=MAX_STREAMS:
                skipped.append("Hit the bounded scan limit. More variants may exist.")
                break
            candidates.append(match.start())
    for offset in candidates:
        try:
            vault=data
            if is_aml:
                dec=lzma.LZMADecompressor(format=lzma.FORMAT_ALONE,memlimit=64*1024*1024)
                vault=dec.decompress(memoryview(data)[offset:],max_length=MAX_VAULT+149)
                if not dec.eof or not vault.startswith(b"\xe5\x1f"):
                    continue
            entries={}
            for key,table in records(vault):
                try:
                    entries[key]=rows(table)
                except (ValueError,UnicodeError) as exc:
                    skipped.append("ITMT at %d: %s" % (offset,exc))
            if entries:
                variants.append({"byte_offset":offset,"tables":entries})
        except (ValueError,lzma.LZMAError) as exc:
            if not is_aml:
                raise
            skipped.append("Candidate at %d: %s" % (offset,exc))
    if not variants:
        raise ValueError("No supported ITMT table decoded. This does not rule out firmware control.")
    return {"sha256":hashlib.sha256(data).hexdigest(),"variants":variants,"skipped":skipped,
            "scope":"static candidates only; confirm selected table and actual limits in a runtime trace"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("file",type=Path)
    p.add_argument("--out")
    args=p.parse_args()
    try:
        with args.file.open("rb") as f:
            data=decode(f.read(MAX_INPUT+1))
        save(data,args.out)
    except (OSError,ValueError) as e:
        p.error(str(e))


if __name__=="__main__":
    main()
