#!/usr/bin/env python3
"""exPunge Metadata Editor • Offline JPEG and PNG editor. Requires Python 3.10+, Tk and ExifTool."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from datetime import datetime
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

# Headings use the same short names as View all tags.
FIELDS = {name: name for name in (
    "Title", "Artist", "Make", "Model", "DateTimeOriginal", "CreateDate",
    "GPSLatitude", "GPSLongitude", "Country", "ImageDescription",
    "Source", "Copyright"
)}

def file_details(path):
    # Request formatted values separately from the numeric GPS read.
    data=json.loads(run(path,"-j","-FileType","-ExifByteOrder",
                        "-EncodingProcess","-PNG:Compression"))[0]
    key="Compression" if data.get("FileType")=="PNG" else "EncodingProcess"
    return (data.get("ExifByteOrder","Not present"),key,data.get(key,"Not present"))

XMP = dict(Title="XMP-dc:Title",
           Country="XMP-photoshop:Country", Source="XMP-photoshop:Source")

def tag(k):
    return XMP.get(k, "EXIF:"+k) + ("-x-default" if k=="Title" else "")

def run(path, *args):
    proc = subprocess.run(["exiftool", "-config", "", *args, str(path.absolute())],
                          capture_output=True, text=True, errors="replace", timeout=60)
    if proc.returncode or proc.stderr.strip():
        raise ValueError(proc.stderr.strip() or "ExifTool could not process this file.")
    return proc.stdout

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()

GPS_KEYS = ("GPSLatitude", "GPSLongitude")

def coordinates(path):
    tags = json.loads(run(path,"-j","-G1","-n","-a","-GPS:GPSLatitude*",
                          "-GPS:GPSLongitude*","-XMP-exif:GPSLatitude","-XMP-exif:GPSLongitude"))[0]
    exif,xmp = {},{}
    for k in GPS_KEYS:
        if "GPS:"+k in tags:
            v = abs(float(tags["GPS:"+k]))
            exif[k] = -v if tags.get("GPS:"+k+"Ref") in ("S","W") else v
        if "XMP-exif:"+k in tags:
            xmp[k] = float(tags["XMP-exif:"+k])
    return exif,xmp

def show_coords(pair):
    return ", ".join(str(pair.get(k,"missing")) for k in GPS_KEYS)

def conflict(pair):
    a,b=pair
    return bool(a and b and (a.keys()!=b.keys() or any(abs(a[k]-b[k])>1e-7 for k in a)))

def read(path,pair=None):
    data = json.loads(run(path, "-j", "-n", "-FileType", "-EXIF:all", *["-"+v for v in XMP.values()]))[0]
    if data.get("FileType") not in ("JPEG","PNG"):
        raise ValueError("Choose a JPEG or PNG image.")
    values = {k:str(data.get(k,"")) for k in FIELDS}
    exif,xmp=pair if pair is not None else coordinates(path)
    for k in GPS_KEYS:
        values[k]=str((exif or xmp).get(k,""))
    return values

def normalize_dates(old, values):
    result = values.copy()
    for key in ("DateTimeOriginal", "CreateDate"):
        if values[key] != old[key]:
            value = values[key].strip()
            result[key] = "" if value == "0000:00:00 00:00:00" else value
    return result

def changes(old,new,allow_empty=False):
    diff = {k:new[k] for k in FIELDS if new[k] != old[k]}
    if not diff and not allow_empty:
        raise ValueError("No changes to save. The suggested settings may already match this photo.")
    for k in ("CreateDate","DateTimeOriginal"):
        if diff.get(k):
            try:
                datetime.strptime(diff[k], "%Y:%m:%d %H:%M:%S")
            except ValueError:
                raise ValueError(f"{FIELDS[k]} needs a real date and time.\n"
                                 "Example: 2011:11:11 11:11:11\n"
                                 "Leave the field blank to remove it.") from None
    if any(k.startswith("GPS") for k in diff):
        if bool(new["GPSLatitude"]) != bool(new["GPSLongitude"]):
            raise ValueError("Enter both coordinates or clear both.")
        for k,limit,refs in (("GPSLatitude",90,"NS"),("GPSLongitude",180,"EW")):
            v = new[k]
            try:
                n = float(v or 0)
            except ValueError:
                raise ValueError(f"{FIELDS[k]} needs decimal degrees, e.g. -27.5. Use a minus sign for south or west.") from None
            if not -limit <= n <= limit:
                raise ValueError(f"{FIELDS[k]} must be between -{limit} and {limit}.")
            diff[k] = format(abs(n),".12f") if v else ""
            diff[k+"Ref"] = refs[n<0] if v else ""
    return diff

import secrets
import zlib

ORDERS={"MM":"Big-endian (Motorola, MM)", "II":"Little-endian (Intel, II)"}
JPEG={"Baseline":"Baseline DCT, Huffman coding","Progressive":"Progressive DCT, Huffman coding"}
PNG={"Fast":"Deflate / fast","Best":"Deflate / best"}

def proposals(png):
    return [secrets.choice(list(ORDERS.values())),secrets.choice(list((PNG if png else JPEG).values()))]

def parse_choice(text,options):
    key=text.lower().strip()
    if not key or key=="keep":return None
    for short,long in options.items():
        if key in (short.lower(),long.lower(),long.split(" (")[0].lower()):
            return short
    raise ValueError("Type "+" or ".join(options)+" or leave it blank to keep the current setting.")

def plan(details,typed):
    order,field,encoding=details
    png=field=="Compression"
    options=PNG if png else JPEG
    byte=parse_choice(typed[0],ORDERS)
    mode=parse_choice(typed[1],options)
    lines=[]
    if byte and ORDERS[byte]!=order:
        lines.append(f"ExifByteOrder\n  Before   {order}\n  After    {ORDERS[byte]}"+
                     ("\n  Adds an EXIF block." if order=="Not present" else ""))
    else:byte=None
    if mode and options[mode]!=encoding:
        lines.append(f"{field}\n  Before   {encoding}\n  After    {options[mode]}")
    else:mode=None
    return byte,mode,lines

def compress_png(path,mode):
    # Keep every non-IDAT chunk intact and compare inflated bytes before saving.
    limit=128*1024*1024
    if path.stat().st_size>limit:raise ValueError("Large PNG. Clear the compression field to keep it.")
    raw=path.read_bytes()
    pos=8
    blocks=[]
    start=end=None
    while pos<len(raw):
        size=int.from_bytes(raw[pos:pos+4],"big")
        kind=raw[pos+4:pos+8]
        stop=pos+size+12
        if stop>len(raw) or zlib.crc32(raw[pos+4:stop-4])!=int.from_bytes(raw[stop-4:stop],"big"):
            raise ValueError("Invalid PNG chunk.")
        if kind==b'acTL':raise ValueError("Animated PNG. Clear the compression field.")
        if kind==b'IDAT':
            if start is None:start=pos
            if end is not None and pos!=end:raise ValueError("Non-contiguous image data.")
            end=stop
            blocks.append(raw[pos+8:stop-4])
        pos=stop
    dec=zlib.decompressobj()
    pixels=dec.decompress(b''.join(blocks),limit)
    if not dec.eof or dec.unused_data:raise ValueError("PNG too large or unusual. Clear the compression field.")
    stream=zlib.compress(pixels,1 if mode=="Fast" else 9)
    if zlib.decompress(stream)!=pixels:raise ValueError("PNG verification failed.")
    chunk=b'IDAT'+stream
    path.write_bytes(raw[:start]+len(stream).to_bytes(4,'big')+chunk+
                     zlib.crc32(chunk).to_bytes(4,'big')+raw[end:])

def transcode(path,mode):
    if mode in PNG:
        compress_png(path,mode)
        return
    if not shutil.which("jpegtran"):
        raise ValueError("JPEG conversion needs jpegtran. Install libjpeg-turbo-progs or clear EncodingProcess.")
    if file_details(path)[2] not in JPEG.values() or not path.read_bytes().endswith(b'\xff\xd9'):
        raise ValueError("Unusual JPEG. Clear EncodingProcess to leave it unchanged.")
    if run(path,"-MPF:all","-Trailer:all").strip():
        raise ValueError("Multi-image or extended JPEG. Clear EncodingProcess.")
    output=path.parent/"converted.tmp"
    flags=["-progressive"] if mode=="Progressive" else []
    proc=subprocess.run(["jpegtran","-copy","all",*flags,"-outfile",str(output),str(path)],
                        capture_output=True,timeout=60)
    if proc.returncode or proc.stderr:raise ValueError("JPEG conversion failed. Clear EncodingProcess and try again.")
    output.chmod(0o600)
    os.replace(output,path)
    if file_details(path)[2]!=JPEG[mode]:raise ValueError("JPEG encoding check failed.")

def snapshot(path):
    return sorted(run(path,"-a","-G1","-s","-n","-u","-EXIF:all","-XMP:all",
                      "-IPTC:all","-ICC_Profile:all","-MakerNotes:all","-Comment",
                      "--ThumbnailOffset","--XMPToolkit").splitlines())

def apply_format(path,byte,mode):
    if mode:
        prior=snapshot(path)
        transcode(path,mode)
        if prior!=snapshot(path):raise ValueError("Conversion changed metadata. Clear EncodingProcess.")
    if byte:
        order=file_details(path)[0]
        if order=="Not present":
            run(path,"-overwrite_original","-ExifByteOrder="+byte,"-EXIF:ExifVersion=0232")
        elif order!=ORDERS[byte]:
            if run(path,"-MakerNotes","-ThumbnailImage","-PreviewImage","-MakerNotes:all").strip():
                raise ValueError("Protected camera data or preview. Clear ExifByteOrder to preserve it.")
            prior=snapshot(path)
            run(path,"-overwrite_original","-EXIF:all=","-ExifByteOrder="+byte,"-tagsFromFile","@","-EXIF:all")
            if prior!=snapshot(path):raise ValueError("Could not preserve all tags. Clear ExifByteOrder.")
        if file_details(path)[0]!=ORDERS[byte]:raise ValueError("Byte order check failed.")

def save(path,original_hash,old,new,byte=None,mode=None):
    if not path.is_file() or not (path.stat().st_mode & 0o222) or not os.access(path,os.W_OK):
        raise PermissionError("Cannot replace a read-only file. Use a privacy export instead.")
    args = changes(old,new,bool(byte or mode))
    if path.is_symlink() or path.stat().st_nlink != 1 or digest(path) != original_hash:
        raise ValueError("Choose a regular file that has not changed since opening.")
    # Stage edits in a private directory on the same filesystem.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder)/path.name
        shutil.copyfile(path,temp)
        temp.chmod(0o600)
        edits=[f"-{tag(k)}={v}" for k,v in args.items()]
        gps_edit="GPSLatitude" in args
        if gps_edit:
            _,existing_xmp=coordinates(temp)
            if existing_xmp:
                for k in GPS_KEYS:
                    raw=format(float(new[k]),".12f") if new[k] else ""
                    edits.append(f"-XMP-exif:{k}={raw}")
        if edits:run(temp,"-overwrite_original",*edits)
        apply_format(temp,byte,mode)
        if gps_edit:
            exif,xmp=coordinates(temp)
            for k in GPS_KEYS:
                expected=float(new[k]) if new[k] else None
                for pair,required in ((exif,True),(xmp,bool(existing_xmp))):
                    if expected is None or not required:
                        valid=k not in pair
                    else:
                        valid=k in pair and abs(pair[k]-expected)<1e-7
                    if not valid:
                        raise ValueError("EXIF/XMP coordinate verification failed. Original unchanged.")
        actual = read(temp)
        for k in FIELDS:
            if k not in args: continue
            if k.startswith("GPS") and new[k] and actual[k]:
                if abs(float(new[k])-float(actual[k])) < 1e-7: continue
            if actual[k] != new[k]:
                raise ValueError(f"Could not verify {FIELDS[k]}. Original unchanged.")
        # Exclusive creation prevents reuse of an earlier backup.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = path.with_name(f"{path.stem}.backup-{stamp}{path.suffix}")
        with path.open("rb") as src, backup.open("xb") as dst:
            os.fchmod(dst.fileno(),0o600)
            shutil.copyfileobj(src,dst)
            dst.flush()
            os.fsync(dst.fileno())
        if digest(backup) != original_hash or digest(path) != original_hash:
            raise ValueError("File changed or backup check failed. Original not replaced.")
        os.replace(temp,path)
        return backup

# Private exports are built from the saved file, never from prefilled form values.
import re

def png_pixels(raw):
    """Keep required PNG blocks and transparency. Omit text, EXIF, profiles and trailers."""
    signature=b"\x89PNG\r\n\x1a\n"
    if not raw.startswith(signature):raise ValueError("Invalid PNG signature.")
    out=bytearray(signature)
    pos=8
    seen=set()
    while pos+12<=len(raw):
        size=int.from_bytes(raw[pos:pos+4],"big")
        kind=raw[pos+4:pos+8]
        stop=pos+size+12
        if stop>len(raw) or zlib.crc32(raw[pos+4:stop-4])!=int.from_bytes(raw[stop-4:stop],"big"):
            raise ValueError("PNG chunk check failed.")
        if kind in (b'acTL',b'fcTL',b'fdAT'):
            raise ValueError("Animated PNGs are not supported for privacy export.")
        if kind in (b'IHDR',b'PLTE',b'tRNS',b'IDAT',b'IEND'):
            if (kind==b'IHDR' and (pos!=8 or size!=13)) or (kind==b'IEND' and size):
                raise ValueError("Invalid PNG structure.")
            out.extend(raw[pos:stop])
            seen.add(kind)
        elif not kind[0]&32:
            raise ValueError("Unsupported critical PNG block.")
        pos=stop
        if kind==b'IEND':
            if {b'IHDR',b'IDAT'}<=seen:return bytes(out)
            break
    raise ValueError("Incomplete PNG.")

def stripped(source,dest):
    if source.stat().st_size>128*1024*1024:
        raise ValueError("Privacy export supports files up to 128 MiB.")
    if dest.suffix==".png":
        dest.write_bytes(png_pixels(source.read_bytes()))
    else:
        if not shutil.which("jpegtran"):
            raise ValueError("JPEG privacy export requires jpegtran (libjpeg-turbo-progs).")
        if run(source,"-MPF:all","-MotionPhoto","-MicroVideo").strip():
            raise ValueError("Multi-picture and motion JPEGs are not supported.")
        args=["jpegtran","-copy","none"]
        if file_details(source)[2].startswith("Progressive"):args.append("-progressive")
        proc=subprocess.run(args+["-outfile",str(dest),str(source)],capture_output=True,timeout=90)
        if proc.returncode or proc.stderr:
            raise ValueError("Could not safely process this JPEG.")
    dest.chmod(0o600)

def audit_copy(path,expected):
    # Read groups and duplicate tags from disk. Reject unexpected embedded metadata.
    tags=run(path,"-a","-u","-G1","-s")
    allowed={"IFD0":{"XResolution","YResolution","ResolutionUnit","YCbCrPositioning"},
             "ExifIFD":{"ExifVersion","ComponentsConfiguration","FlashpixVersion","ColorSpace"},
             "XMP-x":set()}
    for k,v in expected.items():
        if not v:continue
        group=("GPS" if k in GPS_KEYS else "ExifIFD" if k in ("DateTimeOriginal","CreateDate")
               else XMP[k].split(":")[0] if k in XMP else "IFD0")
        allowed.setdefault(group,set()).add(k)
    if expected["GPSLatitude"]:
        allowed["GPS"].update({"GPSLatitudeRef","GPSLongitudeRef","GPSVersionID"})
    structural={"ExifTool","System","File","Composite","JFIF","Adobe"}
    core={"ImageWidth","ImageHeight","BitDepth","ColorType","Compression","Filter",
          "Interlace","Palette","Transparency"}
    extra=[]
    for group,key in re.findall(r'^\[([^]]+)\]\s+(\S+)',tags,re.M):
        if key in ("Warning","Error"):raise ValueError("File warning during verification.")
        if group in structural or (group=="PNG" and key in core):continue
        if key not in allowed.get(group,set()):extra.append(group+":"+key)
    if extra:raise ValueError("Unexpected metadata found: "+", ".join(extra[:6]))
    actual=read(path)
    for k,v in expected.items():
        if actual[k]==v:continue
        if k in GPS_KEYS and actual[k] and v and abs(float(actual[k])-float(v))<1e-7:continue
        raise ValueError("Verification failed for "+k)
    return tags

def export_name(png,token):
    return "export-"+token+(".png" if png else ".jpeg")

def private_copy(path,original_hash,expected,token=None):
    empty=dict.fromkeys(FIELDS,"")
    edits=changes(empty,expected,True)
    if path.is_symlink() or not path.is_file() or digest(path)!=original_hash:
        raise ValueError("File changed or is a link. Reopen the original file.")
    kind=run(path,"-s3","-FileType").strip()
    if kind not in ("JPEG","PNG"):raise ValueError("Choose a JPEG or PNG.")
    suffix=".png" if kind=="PNG" else ".jpeg"
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp=Path(folder)/("image"+suffix)
        stripped(path,temp)
        audit_copy(temp,empty)
        if edits:
            run(temp,"-overwrite_original","-XMPToolkit=",*[f"-{tag(k)}={v}" for k,v in edits.items()])
            audit_copy(temp,expected)
        if run(temp,"-s3","-ImageSize")!=run(path,"-s3","-ImageSize"):
            raise ValueError("Image dimensions changed.")
        verified=digest(temp)
        if digest(path)!=original_hash:raise ValueError("Source changed. Reopen the photo.")
        output=path.parent/export_name(kind=="PNG",token or secrets.token_hex(5))
        with output.open("xb") as dst:
            try:
                os.fchmod(dst.fileno(),0o600)
                with temp.open("rb") as src:shutil.copyfileobj(src,dst)
                dst.flush()
                os.fsync(dst.fileno())
                if digest(output)!=verified:raise ValueError("Saved copy failed verification.")
            except BaseException:
                output.unlink(missing_ok=True)
                raise
        return output

BG, PANEL, INPUT = "#0d1017", "#202735", "#111721"
GOLD, TEXT, DIM = "#ffda49", "#f5f5f6", "#b8bfcc"
FONT = "DejaVu Sans"

def label(parent,text,size=10,color=TEXT,bold=False,**kw):
    return tk.Label(parent,text=text,bg=parent["bg"],fg=color,anchor="w",
                    font=(FONT,size,"bold" if bold else "normal"),**kw)

from tkinter import font as tkfont
from math import sqrt

def tint(a,b,t):
    return "#"+''.join(f"{round(int(a[i:i+2],16)*(1-t)+int(b[i:i+2],16)*t):02x}" for i in (1,3,5))

def capsule(canvas,x,y,w,h,r,top,bottom):
    for i in range(h):
        dy=max(0,r-min(i+.5,h-i-.5))
        inset=round(r-sqrt(max(0,r*r-dy*dy)))
        canvas.create_line(x+inset,y+i,x+w-inset,y+i,
                           fill=tint(top,bottom,i/max(1,h-1)))

class GlassButton(tk.Canvas):
    """Keyboard and mouse activated button with a lit rim and pressed state."""
    def __init__(self,parent,text,action,primary=False):
        self.face=tkfont.Font(family=FONT,size=10,weight="bold")
        self.w=max(75,self.face.measure(text)+42)
        self.h=max(48,self.face.metrics('linespace')+30)
        super().__init__(parent,width=self.w,height=self.h,bg=parent["bg"],
                         takefocus=True,bd=0,highlightthickness=0,cursor="hand2")
        self.action,self.caption,self.primary=action,text,primary
        self.hot=self.down=False
        self.bind("<Enter>",lambda e:self.hover(True))
        self.bind("<Leave>",lambda e:self.hover(False))
        self.bind("<ButtonPress-1>",self.press)
        self.bind("<ButtonRelease-1>",self.release)
        self.bind("<FocusIn>",self.paint)
        self.bind("<FocusOut>",self.paint)
        for key in ("<Return>","<space>","<KP_Enter>"):
            self.bind(key,lambda e:self.invoke())
        self.paint()

    def invoke(self):
        self.action()
        return "break"

    def press(self,event):
        self.focus_set()
        self.down=True
        self.paint()

    def release(self,event):
        fire=self.down and 0<=event.x<self.w and 0<=event.y<self.h
        self.down=False
        self.paint()
        if fire:self.invoke()

    def hover(self,value):
        self.hot=value
        self.paint()

    def paint(self,event=None):
        self.delete("all")
        w,h=self.w,self.h
        lit=self.hot or self.focus_get()==self
        y=5+2*int(self.down)
        base=self["bg"]
        for i in range(5):
            colour=tint(base,"#ffbd25" if self.primary or lit else "#819ccc",
                        (i+1)**2*(.024 if lit else .012 if self.primary else .005))
            capsule(self,i,i,w-i*2,h-i*2,14-i,colour,colour)
        edge=("#fff8bd" if lit else "#ffed9f") if self.primary else (GOLD if lit else "#75869e")
        capsule(self,5,y,w-10,h-10,10,edge,"#946017" if self.primary else "#080b10")
        a,b=("#ffeb85","#ffbd22") if self.primary else ("#404b60","#202633")
        if lit:a,b=tint(a,"#ffffff",.19),tint(b,GOLD,.23)
        if self.down:a,b=b,a
        capsule(self,6,y+1,w-12,h-13,9,a,b)
        if not self.down:
            capsule(self,7,y+2,w-14,(h-16)//2,7,tint(a,"#ffffff",.22),tint(a,b,.36))
        self.create_text(w/2,h/2-1+2*int(self.down),font=self.face,text=self.caption,
                         fill="#1c1404" if self.primary else GOLD if lit else TEXT)

def button(parent,text,action,primary=False):
    return GlassButton(parent,text,action,primary)

def well(cell,var,caption):
    face=tkfont.Font(family=FONT,size=11)
    frame=tk.Canvas(cell,bg=PANEL,highlightthickness=0,bd=0,width=110,
                    height=face.metrics("linespace")+17)
    frame.pack(fill="x")
    e=tk.Entry(frame,textvariable=var,state="disabled",font=face,width=10,
        bg=INPUT,disabledbackground=INPUT,fg=TEXT,insertbackground=GOLD,
        selectbackground=GOLD,selectforeground=BG,relief="flat",bd=0,highlightthickness=0)
    e.place(x=13,rely=.5,anchor="w",relwidth=1,width=-26)
    def paint(event):
        frame.delete("all")
        w,h=frame.winfo_width(),frame.winfo_height()
        focused=e.focus_get()==e
        caption.configure(fg=GOLD if focused else DIM)
        capsule(frame,0,0,w,h,10,"#785b1b" if focused else PANEL,"#705824" if focused else PANEL)
        capsule(frame,2,2,w-4,h-4,8,GOLD if focused else "#070a10",GOLD if focused else "#546076")
        capsule(frame,3,3,w-6,h-6,7,"#090d14",INPUT)
        capsule(frame,4,6,w-8,h-10,6,INPUT,INPUT)
    frame.bind("<Configure>",paint)
    frame.bind("<Button-1>",lambda ev:e.focus_set())
    e.bind("<FocusIn>",paint)
    e.bind("<FocusOut>",paint)
    return e

import base64
import sys

ICON = (
    'iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAMAAAD04JH5AAAC7lBMVEUaGRwjHx0dGx4cGx8aGh4cGyAcGh0cGh4bGh'
    '0ZGR0cGhwZFxsZGR0TFBoMDBIJCQ4bHCIaGh4zMjVUU1V6eHadmpWtqqWLiIUqKzMdGx0RDhM0MzpbWVvV0cr07uP+'
    '/vP+/u3s5tpLSk0aFBUmJSpFREpsammSjom6tazb1cj99eT68N/37tzz6dkfGhohGxxNTFLVzsP68d3++ucVERMaGh'
    '4SERWEfnh3cm4jJC49PEJlY2T59OeZk4wnKDBvbnDLxbnt5db78t/Fv7U7Oj6zrqZDQkUqKi4EAglKR0jo39Ll3MwZ'
    'GyZiXVklJjCppJy+urIbIisPEBein5iJg3o5NjnVyrodITIaHjI4NClUSSxvTy9GOimnjBTWrAr3xwT+1AHatQl2Zx'
    'z+2gD8zQFRT1IvMDePbxOahBTpugbKqAsUGjK4jQz9vAH8xgHVkgXrmgJzbmr2pgFvURL2uAPrpgIyLzTryAz7rgBB'
    'P0T2rAASDxPDgwHMigIpKTYQFTD8zQsrLED82gumkic6OUdfXmFtVUYUDQ36yxb82hfZtivYrIf+1qVbUkkaExX7zS'
    'b6zTaQbVQmHiH9yJj7uIj3tIWyjW8tJBvUtJD61kuwn1HknnD7soD8u4r7tIQ0KCf8yJNTTkrRqWIaEg1mPizumGdY'
    'NyklGhenYj73rHxKLyn8uof32DWMeS20cEz5vpWOVjrTlW/3qXfnjFr2m2fvsoc1JhbniVfsjlroiVXag1NFPDhKMg'
    '8LChb72yTtpHb7ll3Me0/1k10zLRX96Cb+5RsqGhD10K/wkFuhcFf+6VGXiXnXxy7WaAHniQFSRRTi0Gft2Zf+5hDS'
    'v6LWx6/+7jDnnRHvtBQ1JAt4aleFemzFtZ6yoo7Ju6f248trZFu1p5O8rJiom4rdeAJgPQiHWAmrbgf3mwD8tAHRWQ'
    'DJegv///3ifQAKKi3783MPd2UJNzcIaFsFXFMFSEUFVEy9fAELQj13aykAOUMMFyz9b/s8AAAA+nRSTlMACxhHdafI'
    '1+eXOPf9/f38/Yn8/Pz8/Pz8Jv78/Pz9/f38/LX8/Pz9/P39/f39i1j9/P390mf9/Pz8/Pz9/Pz9/f39/Pz9/Pz9/P'
    '39/Pz9/Pz8/f38/P39/f38/f39/f39/f39/fz9/P39/f38/f38/fz9/Pz9/P39/f34/Pz8/f39/Pz9/f39/fz8/P39'
    '/f39/fz9/f39/f39/f38/f39/fv8+vz9/P38/P39/P38/fz9/f39/fz9/fz8/Pz9/fz9/Pz9/P39/fz8/fz9/fz9/f'
    '39/fz9/f39/fz8/f39/P39/P39/Pz9/f39/f39/f39/Pz9/fz9/f39X23y4gAAGjVJREFUeNrtW3lck2e2HneUbCYo'
    'MUFJWVRCaFk0JaABKiQoIbiwhKCGAhaVxZTFhULr1VGh0DhKorWagLUB8VpUQBalIhRbqxU7rY62ShWtGp3RYtG5vf'
    '/d877flwQkIc5M58793d8cBZFanuec85zznvN+ye9+92/7f2uj/nXQo8eMHTd+gtOEiZP+NdgTnClUGp1Oo1MZk/81'
    '2DQKk+UyZaorm/a/xWAaxqZyaDQag+vmOnX6DHd3Hs/9FQ8a45+ehWljJnsCNkBTvbxnzprtA9jufL6vQCDw401nUF'
    '7950GPmvYaYFMQNoXt7zI14BUe+M0PBGjfQGyCIBZtzj8Fe/SkuRPHO1GFkG4Gl/U6Drl7EMYWYGhfTELAC6Y5j/7N'
    'Qw4l5oTSLRSFhLrOnm4NeSAfQaOvfPl83jxfIDCf/huKYNQkFHJnIUq32CNsSnjEPHPIiZhj6Df4PB6PHxE+ZQGQ4s'
    '2mMeb+JiEn3AZooVckqPzFdPvi2PODANovIMo1VCJlRIfyIBABFMo/WIik21jl0oVh8xcsQm4H4ZAPxkZuxyyYEuzB'
    'ZFCpVJlIzPDm+wbyX2FTPf8Bt0mloeJmDVG5wNeXxA6EbIPb06NcY0NEAM0QydlstlgsF0kj+L6+fI+/qwyIAjO7bS'
    '7uQW6T2ES241xY2G2GSIyxweRyuZgSzhcIeGE0p7+tDCwFRuNAT3vBbaK4CZGjkC+eP1MipQD0Egs0YBMf7KXLeIK/'
    'rQzIfordhp62eJjbVqVFBEyNd4v0srotRyYm/pCLRXKRiE0NRgQW0yivvRT6GBJ7cLb55mxbapvHC7QqjSEi3SbA0R'
    'foSxGmIBLLPJAGfBjUlymDUeModHyMRA3raVaRvwJux4LbS0mlsYlcm9FJJpiASCSSL2FHvAG9KEH4EmUwejyHERzl'
    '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'
    'T53/Z/2/4Hl2y/wUbBEgUAAAAASUVORK5CYII='
)
ICON_16 = (
    'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAMAAAAoLQ9TAAACQ1BMVEUAAAAAAAFQTk+Lh4JjYF4hIid4dG6hm4+uqK'
    'C6tKe5s6iuqaCoopkAAABhX16qpZy6tKm0r6SOjJCBfnlXWGIqKzIaGyWdmZFGRUk1Nj4jJSuYfgjasQCTegscHisn'
    'KDF8eXMAAACVkooLDRcWGjOKdhv/5AD50gP/3wBrWiAZHjQWFyB3dXOVkYh4dXEbHCUXGjSgixT4zAL/2ABvWB4ZHj'
    'MeHSWhnJNNTEwkJS4dHy8xLyvRrArxwgTBlQ08NSokJzYsLjimpJ0AAACrp54WGSp7aR3Kpw29mQ3YrwiGcj98Z2Ca'
    'eGAqKy6tqJtzXxH/6AD72wD/2Qftxh2xlSjIkWbjoXLqrH6ec1admpLMqADfsgWrjSW7o2SznT7GlGPemHnnqH7xr4'
    'D/u4g2HhWEgn89MxJXVVVtbHq2nDjzzhrepBXQhwDaj1D9tIb7tIOOWz1mY2BUVF6OjYykl3vvpwD8wQzctDjiqyG8'
    'fRjvpn/9toKtfFIjLwAaGR+0rKRgZ2JcYhm9hwTXk130onz1rHr9sofTpGOccgcAAAClo5vHwbbm3tFXcmNUYS6HY0'
    'rDgFLzwhHEkABHKRCBfXjo3s7VzL3PwrKsnZJRVloFJisqMzMAABeFYg9hPg06NzZkX1pKRkMXFRYAAABbPA8bFBeu'
    'qaCoo51CQkidmpWfm5SOi4Z7eHaZlpBfXF2loZlKS1I5OUDswhGPfnBJTFzdoHR2dXTamG2ZlYryrXz+tYrBvLOwub'
    'RwXCS8eFb47tzPjwP6HqGkAAAApnRSTlMCETdzYRs/a5nE5/zwFkyz2Pb+/v78+ML8/vr5+fr7/GQGnPj8/f39/f38'
    '+fyWcvr8/f39/fz6xkj8/P39/f38/fvtIvL8/f39/fz8+0LY+/38/f39/fz6q7P5/P38/f39/fz8Nof4/Pz9/f39/f'
    'z5c1n5/P39/fz9/fz60SEv/Pz8+/r5+Pz6xg3l+fz+/v7+/PtWvPz+8Na5l3Y1knFIm2Q9HGIJNVoo3wAAAP5JREFU'
    'GNNjYIACRiZmFhiblY2dg5OLexkPL4jHxy8guFxIWGSFqNhKJpCA+CoJSSlpGVk5ebHVCgyKDAxKa5RVVNXUNTS1tH'
    'V0QSr01uobGGoYGZuYmq0zBwlYrLe0sraxtbN3cNzgBDLV2WWjq5u7h+cmL2+fzb5AAUW/Lf4BgUHBIaFh4VsjQHoi'
    't0VFx8TGxSckJiVvTwEKpO5IS8/IzMrOyc3L31kAFChcWVRcUlpWXlFZVb2rppaBoW65Tn1DY1NzS2t1W/umDgaGzq'
    '7d3T17evv29u+bMHHSZKCeKfunTps+Y+as2XPmHpgHsmb+goWLFiuCWJ1LljIAADp8TCIQ1uzgAAAAAElFTkSuQmCC'
)
ICON_32 = (
    'iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAMAAABEpIrGAAACXlBMVEUyLzQAAAAAAAAAAAIMDBU4ODtVUlFgXVoAAA'
    'ABAQQNDhRdWliUkYy7tave18n48N7++uj+/OoCAQwAAAYEBQgkIiFeXVx2c3Coo5vLxbnn4tP99uT069mmoJl3c29G'
    'RkuNiYQyLy/a1Mjt383Euq9raWgnKDAZGyUTFSIGCRW1r6XDvbPl3M7Syrx/fHlYV1olKDwcHikUFyUGCyMjJC4lJj'
    'ErKzOKg33Oyr0oKCyKcxjNqAuegxgxMTQeICw7NSvkugj+3AD+1AA0MzoAAACfmpS/oQ73ygL8zQEWGjEaHTFFQCjM'
    'nAqspJtSSib17dzwxgWrchRiXlsWFx0REh+TfRr/4gDtpgISFzJ9Zxv3xQHHiwVqWCVCPipBP0Q6SEs9PkmalY3ctg'
    'd/aTBSSkl5ZFcAAAMAAACWfBb+2Az81xnivSp5bVaOfWefeFvsqnzLkWwIEhv9yhrIqCuPeDirfFrelWn+u4f9xpK8'
    'iWrTl27Wm3d9XkqDf3v40iqtiDCulBWfZkbcpXzxr4H3s4NhRDXPrynxznGei2btton4qXj8tYMGBwtuZVq4oRi/qE'
    'DXpaP7rX3ajGT+vYoAAAC6nRvVsRavfDedaRHOf1n6sYBiSj76uwP3pwDXglU8OjvnngHgrwCqZCfymQG0j1aWXCUo'
    'UjqShyLRopn/wZv2sYu6ojU6Nj0ZJDIARUbAeEVgX2Gyp5kAO0ERTjxPai20dAmPWDrynGnUjwhcPA3r49OmmYsSQ0'
    'pcXB4yNzd8TTaxclBzSwqvkHAOKjL///d2UAtePw3Tzb+HcF6MXQfmJpfCAAAAx3RSTlMACiFLeqvZ6ixUhN77/f3+'
    '/P4UPGmPwO/8/f38/vr5+/qm/fz7+vz8/Pz8/fz++fv8/Pz8/Pz8/Pz8/f39t/39/f39/ET8/f39/Pz9/f79/f38/J'
    'n9/f39/P37/f39+/38+/35/P1jGv38/f39/Pv9/ab9/f3+/fz8/f395Pz9/f33/fz8uf39/Pz7/Fz3/f39/f38Mv39'
    '/P39/cn8/frN+/38/f38/f39/P38/f36/fv7/Pz7/v37/dv9/Pj99/79+P79+tq6n31UigAAAwxJREFUOMtjYMAKGB'
    'lwAyZmFlY2dhas2jg4uVi5eXj5+AUE2dHMEBIWERUTl5CUkhaQkZSVk+dT4EDIMbMocivwKslISyur8KjKq6lrqGtq'
    'aXHCreTW1uGXltGV0NM3MDQyVjcxVVMz0zA/zgVTwGUhpQDWZmRpZW1tYwaUN1VT15eyhSkQ0dbSNLQzNTO1d3B0cn'
    'K0tjQ1MTG1c5ZhgylwcdUxAWmyc3N09/Bwd7TyNAGqMNTRY4K5QZzfzMTUxMvbAwycfLyACtQ0eH2ZYZ5nk5ZXNzXx'
    '9HOCKjA1BSlQ0IUHla2/qoapiZ19AEje3SnQy9JUzcwkCOHKYD6FEKAmz9AwJw8np3B7UzM1M2dneRk2WFiK8PICTT'
    'AxiYh0cI+Kjok1M3COk49PkIKHpUuijiFQ3tPPJjQy0irJwzpZPiEl1SxRIg2qIF1V2tnOxCvDyckpyt3JKTMrOyc3'
    'L78g70QhzBFsAvrqnhmO7u6gcCgqLiktK6+orKquqkmHeUOm1tjPCSzvUVffUFJZ2lhW0dTc0tIKiw1dX2MbJ3cnD4'
    'e29o6GtsrOis7KqoqWru5SYYiCHt/jRtZOSTYxvb7mff0TJk4qm1zR0tLd1VIGjdEp5v5mGTGWCfrmuVOzpk0PDJwx'
    'c2J316zulomzoSmGXVDeyMhMW0t/alFR0Rz3uXNnzCsHGtEyuRHqzPnSchqyQfp6OQvmFGUFJC2cE75oYncLEEwSgQ'
    'W2q5mWnKpSx+LFc8OXFCypj17a1T2rpaW8eqkoJLC1JPVrtQVVli0PnxO9YmX5qur87okts7orV2dag+NUWMFfnker'
    'ds3adctsFkSvn9RVDnQCUL7NKSo6GBzY7IIb9BVctXU2xm/avCVj66Jt87q6thesdorasRPizPm7/KUFBKWlBZR36+'
    '9Zt2XvvtT92w5MnzNnwUFoUAVLSsv4SwMVCPBLHgo6fHjf/MIeloY5C072QAM7LfEI/y5d3t3mvWy2oizMHEKg0Dka'
    'vhWeN4Tmy7HPD2bhnCKEnBuPHUPioEihAAC0yOMAbUOkIwAAAABJRU5ErkJggg=='
)
ICON_48 = (
    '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'
)

def install_menu():
    """Install for the current user, leaving Downloads independent."""
    data=Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share").absolute()
    folder=data/"exPunge"
    target=folder/"exPunge.py"
    icon=folder/"exPunge.png"
    launcher=data/"applications/exPunge.desktop"
    folder.mkdir(parents=True,exist_ok=True)
    launcher.parent.mkdir(parents=True,exist_ok=True)
    if Path(__file__).resolve()!=target.resolve():
        shutil.copyfile(__file__,target)
    icon.write_bytes(base64.b64decode(ICON))
    launcher.write_text(f"""[Desktop Entry]
Type=Application
Name=exPunge Metadata Editor
Comment=Review and edit JPEG and PNG metadata offline
Exec=/usr/bin/python3 "{str(target).replace('%','%%')}"
Icon={icon}
Terminal=false
Categories=Graphics;Photography;
StartupWMClass=ExPunge
""",encoding="utf-8")
    print("Installed exPunge for this user. Search the Applications menu for exPunge.")

def popup(root,title,text,question=False):
    win=tk.Toplevel(root,bg=INPUT)
    win.title("exPunge   |   "+title)
    if root.winfo_viewable(): win.transient(root)
    label(win,title,13,GOLD,True).pack(anchor="w",padx=20,pady=(18,6))
    label(win,text,wraplength=470,justify="left").pack(anchor="w",padx=20)
    answer=[]
    def ok():
        answer.append(True)
        win.destroy()
    btn=button(win,"Discard edits" if question else "OK",ok,True)
    btn.pack(side="right",padx=18,pady=16)
    if question:
        btn=button(win,"Cancel",win.destroy)
        btn.pack(side="right")
    win.bind("<Escape>",lambda e:win.destroy())
    win.wait_visibility()
    win.grab_set()
    btn.focus_set()
    win.wait_window()
    return bool(answer)

class PhotoPicker:
    def __init__(self,editor):
        self.editor=editor
        self.folder=editor.path.parent if editor.path else Path.home()
        w=self.win=tk.Toplevel(editor.root,bg=BG)
        w.title("Open photo   |   exPunge")
        w.transient(editor.root)
        w.minsize(590,390)
        top=tk.Frame(w,bg=BG)
        top.pack(fill="x",padx=16,pady=(14,10))
        label(top,"Open photo",15,GOLD,True).pack(side="left")
        for name,p in [("Up",None),("Home",Path.home()),("Pictures",Path.home()/"Pictures"),
                       ("Downloads",Path.home()/"Downloads")]:
            if p is None or p.is_dir():
                button(top,name,lambda p=p:self.browse(p or self.folder.parent)).pack(side="right",padx=2)
        self.location=tk.Entry(w,bg=INPUT,fg=TEXT,insertbackground=GOLD,
            selectbackground=GOLD,selectforeground=BG,highlightcolor=GOLD,
            highlightbackground="#383b44",highlightthickness=1,relief="flat",font=(FONT,11))
        self.location.pack(fill="x",padx=18,ipady=7)
        self.location.bind("<Return>",self.goto)
        self.note=label(w,"",9,DIM,wraplength=550)
        self.note.pack(fill="x",padx=18,pady=7)
        bottom=tk.Frame(w,bg=BG)
        bottom.pack(side="bottom",fill="x",padx=16,pady=12)
        button(bottom,"Open",self.open,True).pack(side="right")
        button(bottom,"Cancel",w.destroy).pack(side="right",padx=8)
        self.hidden=tk.BooleanVar()
        tk.Checkbutton(bottom,text="Show hidden files",variable=self.hidden,
            command=lambda:self.browse(self.folder),bg=BG,fg=DIM,selectcolor=INPUT,
            activeforeground=GOLD,activebackground=BG,highlightthickness=0).pack(side="left")
        body=tk.Frame(w,bg=INPUT)
        body.pack(fill="both",expand=True,padx=18)
        self.items=tk.Listbox(body,bg=INPUT,fg=TEXT,font=(FONT,11),width=68,height=15,
            bd=0,activestyle="none",highlightcolor=GOLD,highlightbackground=INPUT,
            highlightthickness=1,selectbackground=GOLD,selectforeground=BG,exportselection=False)
        sy=ttk.Scrollbar(body,command=self.items.yview)
        sy.pack(side="right",fill="y")
        self.items.configure(yscrollcommand=sy.set)
        self.items.pack(fill="both",expand=True)
        self.items.bind("<Double-Button-1>",self.open)
        self.items.bind("<Return>",self.open)
        self.items.bind("<BackSpace>",lambda e:self.browse(self.folder.parent))
        w.bind("<Control-l>",lambda e:(self.location.focus_set(),self.location.selection_range(0,"end")))
        w.bind("<Escape>",lambda e:w.destroy())
        self.paths=[]
        self.browse(self.folder)
        w.wait_visibility()
        w.grab_set()
        self.items.focus_set()

    def goto(self,event=None):
        p=Path(self.location.get()).expanduser()
        self.select(self.folder/p)

    def browse(self,path):
        try:
            path=Path(os.path.abspath(path))
            folders,photos=[],[]
            for p in path.iterdir():
                if not self.hidden.get() and p.name.startswith("."): continue
                if p.is_dir(): folders.append(p)
                elif p.suffix.lower() in (".jpeg",".png",".jpg") and p.is_file(): photos.append(p)
        except OSError as exc:
            self.note.config(text=str(exc),fg=GOLD)
            return
        self.folder=path
        self.location.delete(0,"end")
        self.location.insert(0,str(path))
        self.location.xview_moveto(1)
        self.items.delete(0,"end")
        self.paths=[]
        for group,prefix in [(folders,"DIR"),(photos,"")]:
            for p in sorted(group,key=lambda x:x.name.casefold()):
                self.paths.append(p)
                self.items.insert("end",f'  {prefix or p.suffix[1:].upper():<5}    {p.name}')
                if prefix:self.items.itemconfig("end",fg=GOLD)
        self.note.config(text=f"{len(photos)} photos   •   JPEG / PNG     |     Double-click to open or enter a path above.",fg=DIM)
        self.items.yview_moveto(0)

    def open(self,event=None):
        if self.location.get()!=str(self.folder):
            return self.goto()
        choice=self.items.curselection()
        if choice:self.select(self.paths[choice[0]])
        else:self.note.config(text="Select a photo or folder first.",fg=GOLD)

    def select(self,p):
        if p.is_dir():
            self.browse(p)
            self.items.focus_set()
        elif p.is_file() and p.suffix.lower() in (".jpeg",".jpg",".png"):
            self.win.destroy()
            if self.editor.discard():self.editor.load(p)
        else:self.note.config(text="Choose a folder or an existing JPEG or PNG.",fg=GOLD)

class Editor:
    def __init__(self,root):
        self.root,self.path,self.old = root,None,{}
        self.tag_windows = set()
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Vertical.TScrollbar", background="#484d59", troughcolor=BG,
                        arrowcolor=GOLD, bordercolor=BG, lightcolor=BG, darkcolor=BG)
        style.map("Vertical.TScrollbar",background=[("active","#656a73")])
        root.title("exPunge Metadata Editor")
        root.configure(bg=BG)
        root.minsize(740,550)
        bar=tk.Frame(root,bg=BG)
        bar.pack(fill="x",padx=22,pady=9)
        self.icon=tk.PhotoImage(data=ICON)
        self.badge=tk.PhotoImage(data=ICON_32)
        self.small=tk.PhotoImage(data=ICON_16)
        self.medium=tk.PhotoImage(data=ICON_48)
        root.iconphoto(True,self.icon,self.medium,self.badge,self.small)
        tk.Label(bar,image=self.medium,bg=BG,bd=0).pack(side="left",padx=(0,10))
        label(bar,"exPunge",21,GOLD,True).pack(side="left")
        label(bar,"Metadata Editor",11,DIM).pack(side="left",padx=10)
        button(bar,"Open photo…",self.choose,True).pack(side="right")
        self.last_button=button(bar,"Last save",self.show_save)
        seam=tk.Canvas(root,bg=BG,bd=0,highlightthickness=0,height=2)
        seam.pack(fill="x",padx=22,pady=(0,8))
        def shine(event):
            seam.delete("all")
            for i in range(100):
                seam.create_line(i*event.width/100,0,(i+1)*event.width/100+1,0,
                                 fill=tint("#f7c543","#252f41",min(1,i/48)))
        seam.bind("<Configure>",shine)
        self.info=label(root,"Open a JPEG or PNG to start",14,TEXT,True,wraplength=700)
        self.info.pack(fill="x",padx=23)
        self.folder=label(root,"Offline editing   /   EXIF + XMP",9,DIM,wraplength=710)
        self.folder.pack(fill="x",padx=23,pady=(1,7))
        self.settings=[tk.StringVar(),tk.StringVar()]
        self.defaults=["",""]
        self.details=("Not present","EncodingProcess","Not present")
        strip=tk.Frame(root,bg=PANEL,padx=15,pady=5)
        strip.pack(fill="x",padx=20,pady=(0,5))
        self.captions=[]
        self.inputs=[]
        for i,name in enumerate(("ExifByteOrder","EncodingProcess")):
            strip.columnconfigure(i,weight=1,uniform="format")
            cell=tk.Frame(strip,bg=PANEL)
            cell.grid(row=0,column=i,sticky="ew",padx=6)
            caption=label(cell,name,9,DIM,True)
            caption.pack(fill="x",padx=4,pady=(0,2))
            self.captions.append(caption)
            self.inputs.append(well(cell,self.settings[i],caption))
        self.tip=label(strip,"Random suggestions on open. Clear either field to keep its saved setting.",9,GOLD)
        self.tip.grid(row=1,columnspan=2,sticky="w",padx=7,pady=(3,0))
        footer=tk.Frame(root,bg=BG)
        footer.pack(fill="x",side="bottom",padx=20,pady=8)
        button(footer,"View all tags",self.inspect).pack(side="left")
        button(footer,"Wipe Only",lambda:self.privacy(False)).pack(side="left")
        button(footer,"Wipe & Replace",lambda:self.privacy(True)).pack(side="left")
        button(footer,"Review edits…",self.review,True).pack(side="right")
        self.status=label(footer,"",9,GOLD)
        self.status.pack(side="right",padx=3)
        holder=tk.Frame(root,bg=BG)
        holder.pack(fill="both",expand=True,padx=20)
        canvas=tk.Canvas(holder,bg=BG,highlightthickness=0,width=860,height=min(435,max(255,root.winfo_screenheight()-300)))
        scroll=ttk.Scrollbar(holder,command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        canvas.pack(side="left",expand=True,fill="both")
        body=tk.Frame(canvas,bg=PANEL,padx=15,pady=6,highlightthickness=1,highlightbackground="#495468")
        win=canvas.create_window(0,0,window=body,anchor="nw")
        body.bind("<Configure>",lambda e:canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",lambda e:canvas.itemconfigure(win,width=e.width))
        for event,d in [("<Button-4>",-1),("<Button-5>",1)]:
            root.bind(event,lambda e,d=d:canvas.yview_scroll(d,"units"))
        body.columnconfigure((0,1),weight=1,uniform="fields")
        self.entries={}
        self.vars={}
        for i,(key,title) in enumerate(FIELDS.items()):
            row,col=divmod(i,2)
            cell=tk.Frame(body,bg=PANEL)
            cell.grid(row=row,column=col,sticky="ew",padx=6,pady=2)
            caption=label(cell,title,9,DIM,True)
            caption.pack(fill="x",padx=4,pady=(0,2))
            var=self.vars[key]=tk.StringVar()
            e=self.entries[key]=well(cell,var,caption)
            var.trace_add("write",self.dirty)
            e.bind("<FocusIn>",lambda ev,cell=cell:canvas.yview_moveto(
                max(0,min((cell.winfo_y()-35)/body.winfo_height(),
                          1-canvas.winfo_height()/body.winfo_height())))
                if cell.winfo_y()<canvas.canvasy(0) or
                   cell.winfo_y()+65>canvas.canvasy(canvas.winfo_height()) else None,add="+")
        label(body,"Dates   YYYY:MM:DD HH:MM:SS     •     GPS   Negative for south or west. Clear both to remove.",
              9,GOLD,wraplength=665,justify="left").grid(row=6,columnspan=2,sticky="w",padx=5,pady=(9,2))
        label(body,"Wipes save export-*.jpeg or export-*.png beside the original. Review edits keeps a backup.",
              9,DIM,wraplength=665,justify="left").grid(row=7,columnspan=2,sticky="w",padx=5)
        root.protocol("WM_DELETE_WINDOW",lambda:self.discard() and root.destroy())
        root.bind("<Control-o>",lambda e:self.choose())

    def dirty(self,*_):
        if self.path:
            n=sum(v!=self.old[k] for k,v in self.values().items())
            self.status.config(text=f"{n} edited" if n else "Saved file")

    def values(self):
        return {k:v.get() for k,v in self.vars.items()}

    def discard(self):
        return not self.path or (self.values()==self.old and self.typed()==self.defaults) or popup(self.root,
            "Unsaved edits","Discard changes to "+self.path.name+"?",question=True)

    def choose(self):
        self.picker=PhotoPicker(self)

    def typed(self):
        return [v.get() for v in self.settings]

    def load(self,path,suggest=True):
        try:
            before=digest(path)
            pair=coordinates(path)
            data=read(path,pair)
            order,encoding_key,encoding=file_details(path)
        except Exception as exc:
            return popup(self.root,"Could not open photo",str(exc))
        for win in list(self.tag_windows):
            win.destroy()
        self.path,self.original_hash,self.old=path,before,data
        self.root.title(path.name+"   |   exPunge Metadata Editor")
        self.info.config(text=path.name,fg=GOLD)
        self.details=(order,encoding_key,encoding)
        png=encoding_key=="Compression"
        self.defaults=proposals(png) if suggest else ["",""]
        for i,(name,value) in enumerate([("ExifByteOrder",order),(encoding_key,encoding)]):
            self.captions[i].configure(text=name+"    •    Saved: "+value)
            self.settings[i].set(self.defaults[i])
            self.inputs[i].configure(state="normal")
            self.inputs[i].xview_moveto(0)
        hint="Fast / Best" if png else "Baseline / Progressive"
        self.tip.configure(text=("Random suggestions" if suggest else "Saved")+
                           "   •   Type MM / II and "+hint+". Clear to keep saved values.")
        self.gps_pair=pair
        note=""
        if conflict(pair):
            note="GPS conflict. Showing EXIF. XMP also contains "+show_coords(pair)+". Edit or clear both fields to update both copies."
        elif pair[1]:
            note="Coordinates stored in "+("EXIF and XMP." if pair[0] else "XMP only.")
        self.folder.config(text=str(path.parent)+("\n"+note if note else ""),fg=GOLD if conflict(pair) else DIM)
        for k,e in self.entries.items():
            e.config(state="normal")
            self.vars[k].set(data[k])
            e.xview_moveto(0)

    def panel(self,title,content,tags=False):
        win=tk.Toplevel(self.root,bg=BG)
        win.title(title+"  |  "+self.path.name+"  |  exPunge")
        win.transient(self.root)
        label(win,self.path.name,13,GOLD,True,wraplength=625).pack(fill="x",padx=16,pady=10)
        box=ScrolledText(win,width=78 if tags else 62,height=23 if tags else 13,
            bg="black",fg=GOLD,insertbackground=GOLD,selectbackground=GOLD,
            selectforeground=BG,wrap="word",font=("DejaVu Sans Mono",10),
            relief="flat",padx=12,pady=10,highlightthickness=0)
        box.vbar.configure(bg=INPUT,troughcolor=BG,activebackground=GOLD,highlightthickness=0)
        win.tag_box=box
        box.pack(fill="both",expand=True,padx=15)
        box.insert("1.0",content)
        box.configure(state="disabled")
        win.bind("<Escape>",lambda e:win.destroy())
        return win

    def inspect(self):
        if not self.path: return popup(self.root,"View tags","Open a photo first.")
        try:
            tags=run(self.path,"-a","-G1","-s")
        except Exception as exc:
            return popup(self.root,"Cannot read tags",str(exc))
        win=self.panel("Saved tags",tags,True)
        # Flag common personal data in the complete tag list, including non-form tags.
        box=win.tag_box
        box.tag_configure("private",foreground="#ff9891")
        box.tag_configure("context",foreground="#8bd6ff")
        for index,line in enumerate(tags.splitlines(),1):
            field=line.split(":",1)[0].lower()
            if any(x in field for x in ("location","latitude","longitude","gpsposition","serial","artist","creator","author","owner","email","region","city","country","address","person","comment","description","thumbnail","previewimage")):
                box.tag_add("private",f"{index}.0",f"{index}.end")
            elif any(x in field for x in ("date","time","software","toolkit","make","model")):
                box.tag_add("context",f"{index}.0",f"{index}.end")
        label(win,"Pink highlights possible private data. Blue highlights dates and tools. Check all tags.",9,DIM).pack(pady=(8,0))
        self.tag_windows.add(win)
        win.bind("<Destroy>",lambda e:self.tag_windows.discard(win) if e.widget==win else None)
        button(win,"Close",win.destroy).pack(anchor="e",padx=15,pady=10)

    def privacy(self,replace):
        if not self.path:return popup(self.root,"Privacy export","Open a photo first.")
        if self.values()!=self.old or self.typed()!=self.defaults:
            return popup(self.root,"Unsaved edits","Save your edits first, or reopen the photo to discard them. Privacy export uses the saved file.")
        token=secrets.token_hex(5)
        name=export_name(self.details[1]=="Compression",token)
        if not replace:return self.export_review(dict.fromkeys(FIELDS,""),token)
        win=tk.Toplevel(self.root,bg=BG)
        win.title("Wipe & Replace   |   exPunge")
        win.transient(self.root)
        label(win,"Choose what to add",14,GOLD,True).pack(anchor="w",padx=18,pady=(12,4))
        label(win,"Only values you enter here will be added to the stripped copy.",10,DIM).pack(anchor="w",padx=18)
        label(win,f"Save as   {name}",10,GOLD,True).pack(anchor="w",padx=18,pady=(6,0))
        label(win,f"Folder     {self.path.parent}",9,DIM,wraplength=580,justify="left").pack(anchor="w",padx=18)
        form=tk.Frame(win,bg=PANEL,padx=10,pady=6)
        form.pack(fill="both",expand=True,padx=18,pady=10)
        form.columnconfigure((0,1),weight=1,uniform="edit")
        variables={}
        first=None
        for i,key in enumerate(FIELDS):
            cell=tk.Frame(form,bg=PANEL)
            cell.grid(row=i//2,column=i%2,sticky="ew",padx=6,pady=2)
            caption=label(cell,key,9,DIM,True)
            caption.pack(fill="x")
            variables[key]=tk.StringVar()
            entry=well(cell,variables[key],caption)
            entry.configure(state="normal",width=28)
            if first is None:first=entry
        label(win,"YYYY:MM:DD HH:MM:SS   •   GPS in decimal degrees, negative for south or west.",9,DIM).pack(padx=18)
        def proceed():
            try:
                chosen={k:v.get().strip() for k,v in variables.items()}
                changes(dict.fromkeys(FIELDS,""),chosen)
            except ValueError as exc:
                popup(win,"Check your entries",str(exc))
                win.grab_set()
                return
            self.export_review(chosen,token,win)
        button(win,"Cancel",win.destroy).pack(side="left",padx=18,pady=10)
        button(win,"Review copy…",proceed,True).pack(side="right",padx=18,pady=10)
        win.bind("<Escape>",lambda e:win.destroy())
        win.wait_visibility()
        win.grab_set()
        first.focus_set()

    def saved(self,path,backup=None):
        self.last_save=(path.absolute(),backup.absolute() if backup else None)
        if not self.last_button.winfo_manager():
            self.last_button.pack(side="right",padx=6)
        self.show_save()

    def show_save(self):
        path,backup=self.last_save
        win=tk.Toplevel(self.root,bg=BG)
        win.title("exPunge   |   Last save")
        win.transient(self.root)
        title="Edits saved" if backup else "Copy saved and verified"
        label(win,title,15,GOLD,True).pack(anchor="w",padx=20,pady=(18,6))
        note="The backup contains the original metadata." if backup else "The original is unchanged. Check the copy before sharing."
        label(win,note,10,DIM).pack(anchor="w",padx=20,pady=(0,10))
        for heading,target in [("Saved file",path),("Original backup",backup)]:
            if target is None:continue
            label(win,heading,10,DIM,True).pack(anchor="w",padx=20)
            label(win,str(target),11,TEXT,True,wraplength=540,justify="left").pack(
                fill="x",padx=20,pady=(3,12))
        status=label(win,"",9,GOLD,wraplength=500,justify="left")
        status.pack(anchor="w",padx=20)
        def copy_path():
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
            status.configure(text="Saved file path copied.")
        def open_folder():
            try:
                subprocess.Popen(["xdg-open",str(path.parent)])
                status.configure(text="Opening "+str(path.parent))
            except OSError:
                status.configure(text="Could not start the file manager. Copy the path instead.")
        button(win,"Open folder",open_folder).pack(side="left",padx=(16,4),pady=12)
        button(win,"Copy path",copy_path).pack(side="left",pady=12)
        button(win,"Done",win.destroy,True).pack(side="right",padx=16,pady=12)
        win.bind("<Escape>",lambda event:win.destroy())
        win.update_idletasks()
        x=self.root.winfo_rootx()+(self.root.winfo_width()-win.winfo_reqwidth())//2
        y=self.root.winfo_rooty()+(self.root.winfo_height()-win.winfo_reqheight())//2
        win.geometry(f"+{max(x,0)}+{max(y,0)}")
        win.wait_visibility()
        win.lift()
        win.grab_set()
        win.focus_set()

    def export_review(self,chosen,token,form=None):
        added=[f"{k}   {v}" for k,v in chosen.items() if v]
        mode="Wipe & Replace" if added else "Wipe Only"
        destination=self.path.parent/export_name(self.details[1]=="Compression",token)
        report=[mode,f"Save copy to\n{destination}","The original stays unchanged.",
                "Removes old metadata, including GPS, previews, comments and colour profiles. Orientation or colours may look different.",
                "Visible details, pixel data and hidden content within pixels remain. Random format settings are ignored.",
                "Fields to add","\n".join(added) or "None"]
        if added:report.append("Replacement values may identify you. Technical tags may be generated.")
        win=self.panel(mode,"\n\n".join(report))
        def cancel(event=None):
            win.destroy()
            if form:form.grab_set()
        def commit():
            win.destroy()
            try:
                output=private_copy(self.path,self.original_hash,chosen,token)
            except Exception as exc:
                popup(form or self.root,"Export stopped",str(exc))
                if form:form.grab_set()
                return
            if form:form.destroy()
            self.load(output,suggest=False)
            self.saved(output)
        win.protocol("WM_DELETE_WINDOW",cancel)
        win.bind("<Escape>",cancel)
        button(win,"Back" if form else "Cancel",cancel).pack(side="left",padx=15,pady=10)
        button(win,"Create verified copy",commit,True).pack(side="right",padx=15,pady=10)
        win.wait_visibility()
        win.grab_set()

    def review(self):
        if not self.path: return popup(self.root,"Review","Open a photo first.")
        new=normalize_dates(self.old,self.values())
        try:
            byte,mode,technical=plan(self.details,self.typed())
            changes(self.old,new,bool(technical))
        except ValueError as exc:
            return popup(self.root,"Check your entries",str(exc))
        lines=[f"{name}\n  Before   {self.old[k] or '(empty)'}\n  After    {new[k] or '(remove)'}"
               for k,name in FIELDS.items() if self.old[k]!=new[k]]
        lines=technical+lines
        gps_edit=any(new[k]!=self.old[k] for k in GPS_KEYS)
        if self.gps_pair[1]:
            if gps_edit:
                lines.insert(0,"EXIF and XMP coordinates\n  Old XMP   "+show_coords(self.gps_pair[1])+
                             "\n  Both after   "+(show_coords(new) if new["GPSLatitude"] else "(remove)"))
            elif conflict(self.gps_pair):
                lines.insert(0,"Warning: different EXIF and XMP coordinates will remain.")
        win=self.panel("Review changes","\n\n".join(lines))
        label(win,"A verified backup will be saved beside this file before replacement.",9,DIM,
              wraplength=530).pack(anchor="w",padx=15,pady=8)
        def commit():
            win.destroy()
            try:
                backup=save(self.path,self.original_hash,self.old,new,byte,mode)
            except Exception as exc:
                return popup(self.root,"Photo not replaced",str(exc))
            self.load(self.path,suggest=False)
            self.saved(self.path,backup)
        button(win,"Cancel",win.destroy).pack(side="left",padx=15,pady=10)
        button(win,"Back up and replace",commit,True).pack(side="right",padx=15,pady=10)
        win.wait_visibility()
        win.grab_set()

if __name__=="__main__":
    if sys.argv[1:]==["--version"]:
        print("exPunge 1.0.0-rc1")
        sys.exit(0)
    if sys.argv[1:]==["--install-menu"]:
        install_menu()
        sys.exit(0)
    window=tk.Tk(className="ExPunge")
    if not shutil.which("exiftool"):
        window.withdraw()
        popup(window,"ExifTool missing","Install libimage-exiftool-perl first.")
    else:
        Editor(window)
        window.mainloop()
