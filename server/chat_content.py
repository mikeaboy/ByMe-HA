"""Local message format. Attachments stay within the selected conversation."""
import base64
import io
import re
import unicodedata

SEPARATOR="\x1e"
LIMIT=12000
GROUP_LIMIT=120000
MAX_JPEG=360000


def text_only(text,limit=LIMIT):
    if not isinstance(text,str) or not text.strip() or len(text)>limit:
        raise ValueError(f"請輸入 1 至 {limit:,} 字，或附上圖片。")
    if any(unicodedata.category(c) in ("Cc","Cs") and c not in "\t\r\n" for c in text):
        raise ValueError("訊息包含無法傳送的控制字元。")
    return text.replace("\r\n","\n").replace("\r","\n")


def image_data(source):
    from PIL import Image,ImageOps
    if source.width*source.height>32000000:
        raise ValueError("圖片超過 3,200 萬像素，請縮小後再傳。")
    image=ImageOps.exif_transpose(source).convert("RGBA")
    image.thumbnail((1600,1600),Image.Resampling.LANCZOS)
    rgb=Image.new("RGB",image.size,"white")
    rgb.paste(image,mask=image.getchannel("A"))
    for quality in (90,82,72,60,50):
        buf=io.BytesIO()
        rgb.save(buf,format="JPEG",quality=quality,optimize=True)
        if buf.tell()<=MAX_JPEG:
            return base64.b64encode(buf.getvalue()).decode("ascii")
        if quality<=72:rgb.thumbnail((1100,1100))
    raise ValueError("圖片過大，請先裁切。")


def pack(text,image=None):
    if not image:return text
    default="📎 "+unpack_file(image)[0] if named(image) else "📷 圖片"
    return (text if text.strip() else default)+SEPARATOR+image


def split(body):
    text,_,data=body.partition(SEPARATOR)
    return text,data


def validate(body,limit=LIMIT):
    text,data=split(body)
    text=text_only(text,limit)
    if named(data):
        name,payload=unpack_file(data)
        return pack(text,file_data(name,decode(payload)))
    if data:
        if len(data)>MAX_JPEG*4//3 or not re.fullmatch("[A-Za-z0-9+/]+=*",data):
            raise ValueError("圖片格式錯誤")
        raw=base64.b64decode(data,validate=True)
        if not raw.startswith(b"\xff\xd8") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("圖片格式錯誤")
    return pack(text,data)


def blocks(body):
    text,data=split(body)
    content=[dict(type="text",text=text)]
    if named(data):
        from urllib.parse import quote
        name,payload=unpack_file(data)
        ext=name.rsplit(".",1)[1].lower()
        resource=dict(uri="byme-attachment://local/"+quote(name,safe=""),mimeType=MIMES[ext])
        if ext in OFFICE or ext=="pdf":resource["blob"]=payload
        else:
            decoded=decode(payload).decode("utf-8-sig")
            if len(decoded.encode("unicode_escape"))>320000:resource["blob"]=payload
            else:resource["text"]=decoded
        content.append(dict(type="resource",resource=resource))
    elif data:content.append(dict(type="image",mimeType="image/jpeg",data=data))
    return content


# Existing JPEG payloads stay readable. Named files use a prefix outside Base64.
MIMES={
    "pdf":"application/pdf",
    "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx":"application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "csv":"text/csv","txt":"text/plain","md":"text/markdown","json":"application/json",
}
for ext in "py js ts css html yaml yml sql sh java cpp c h rb rs go swift toml xml".split():
    MIMES[ext]="text/plain"
OFFICE={"xlsx":"xl/workbook.xml","docx":"word/document.xml","pptx":"ppt/presentation.xml"}


def named(data):
    return bool(data) and data.startswith("!")


def unpack_file(data):
    name,sep,payload=data[1:].partition("|")
    if (not sep or not name or len(name)>120 or name[0]=="." or name!=name.strip()
            or any(c in '/\\:*?"<>|' or not c.isprintable() for c in name)
            or "." not in name or name.rsplit(".",1)[1].lower() not in MIMES):
        raise ValueError("不支援的檔名或檔案類型")
    return name,payload


def decode(data,maximum=MAX_JPEG):
    if not isinstance(data,str) or not data or len(data)>4*((maximum+2)//3):
        raise ValueError("附件為空或超過大小上限")
    raw=base64.b64decode(data,validate=True)
    if len(raw)>maximum:raise ValueError("附件過大")
    return raw


def file_data(name,raw):
    import zipfile
    if not isinstance(name,str) or "|" in name or not raw or len(raw)>MAX_JPEG:
        raise ValueError("檔名無效、檔案空白或超過 360 KB")
    data="!"+name+"|"+base64.b64encode(raw).decode("ascii")
    unpack_file(data)
    ext=name.rsplit(".",1)[1].lower()
    if ext=="pdf":
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-1024:]:
            raise ValueError("PDF 格式錯誤")
    elif ext in OFFICE:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                if not {"[Content_Types].xml",OFFICE[ext]}.issubset(z.namelist()):
                    raise ValueError("Office 格式錯誤")
                if any(n.lower().endswith("vbaproject.bin") for n in z.namelist()):
                    raise ValueError("不支援內嵌巨集")
        except (zipfile.BadZipFile,NotImplementedError,RuntimeError,OverflowError) as exc:
            raise ValueError("Office 格式錯誤") from exc
    else:
        text_only(raw.decode("utf-8-sig"),MAX_JPEG)
    return data


def summary(body):
    text,data=split(body)
    if not data:return text
    if named(data):
        name=unpack_file(data)[0]
        return text if text=="📎 "+name else text+" [附件："+name+"]"
    return text+" [附圖]"


def inbound(tool,args):
    if not isinstance(args,dict):raise ValueError()
    target=args.get("reply_to")
    notice=args.get("request_id")
    if ("reply_to" in args)==("request_id" in args):raise ValueError("指定一個收件目標")
    if not isinstance(target or notice,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",target or notice):raise ValueError()
    allowed={"reply_to","request_id","caption","data"}
    caption=args.get("caption","")
    if not isinstance(caption,str):raise ValueError()
    if caption:caption=text_only(caption,5000)
    if tool=="send_image":
        from PIL import Image
        raw=decode(args["data"],720000)
        try:
            with Image.open(io.BytesIO(raw),formats=("JPEG","PNG","WEBP")) as pic:
                if pic.width*pic.height>12000000:raise ValueError("圖片解析度過大")
                attachment=image_data(pic)
        except (OSError,SyntaxError,Image.DecompressionBombError) as exc:
            raise ValueError("圖片格式錯誤") from exc
    else:
        allowed.update(("filename","encoding"))
        encoding=args.get("encoding","base64")
        if encoding not in ("base64","utf8") or not isinstance(args["data"],str):raise ValueError()
        raw=args["data"].encode() if encoding=="utf8" else decode(args["data"])
        attachment=file_data(args["filename"],raw)
    if set(args)-allowed:raise ValueError()
    return pack(caption,attachment)


def attachment_tools():
    for tool in ("send_image","send_file"):
        image=tool=="send_image"
        props={
            "reply_to":dict(type="string",description="ID of the message already read, including a group turn. Omit request_id."),
            "request_id":dict(type="string",description="Unique ID for a proactive PRIVATE message only. Omit reply_to."),
            "caption":dict(type="string",maxLength=5000),
            "data":dict(type="string",description="Actual bytes as standard Base64, no URL, data URI or path. For utf8 use literal text."),
        }
        if not image:
            props["filename"]=dict(type="string",maxLength=120)
            props["encoding"]=dict(type="string",enum=["base64","utf8"])
        formats=("JPEG, PNG or WebP up to 720000 bytes, converted to JPEG" if image else
                 "PDF, XLSX, DOCX, PPTX or UTF-8 text, CSV and code up to 360000 bytes. Use encoding utf8 for literal text")
        yield dict(name=tool,description=("Send "+formats+". Choose exactly one of reply_to or request_id. "
            "Replaces send_message for this reply. Only send content you actually have, never invent file bytes."),
            inputSchema=dict(type="object",properties=props,required=["data"] if image else ["data","filename"],additionalProperties=False),
            annotations=dict(readOnlyHint=False,destructiveHint=False,idempotentHint=True,openWorldHint=False))


def install_replies(db):
    db.execute("CREATE TABLE IF NOT EXISTS chat_replies(seq INTEGER PRIMARY KEY, parent INTEGER NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_parents ON chat_replies(parent)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_chat_reply AFTER DELETE ON messages BEGIN
        DELETE FROM chat_replies WHERE seq=old.seq OR parent=old.seq;
    END""")


def quote_for(db,room,seq,floor):
    row=db.execute("""SELECT p.id,p.body FROM chat_replies r JOIN messages p ON p.seq=r.parent
        WHERE r.seq=? AND p.room=? AND p.seq>? AND p.seq<?""",(seq,room,floor,seq)).fetchone()
    if row:
        return {"author":"resident" if row[0].startswith("reply:") else "owner",
                "excerpt":summary(row[1])[:800]}


QUOTE_HELP="引用原文時在回覆開頭放 [[QUOTE:實際序號]] 再寫回答。只能選本聊天室已讀的真實序號，不要猜測或要求屋主查編號。"


def extract_quote(body):
    text,data=split(body)
    match=re.match(r"^\s*\[\[QUOTE:([1-9][0-9]{0,18})\]\]\s*",text)
    if not match:return body,None
    rest=text[match.end():]
    if not rest.strip() and not data:return body,None
    seq=int(match[1])
    return pack(rest,data),seq if seq<2**63 else None


def save_direct_quote(db,room,reply,parent,floor):
    if parent is None or floor is None:return
    db.execute("""INSERT INTO chat_replies SELECT ?,seq FROM messages
        WHERE room=? AND seq=? AND seq>? AND seq<? AND id NOT LIKE 'task:%' AND id NOT LIKE 'legacy:%'""",
        (reply,room,parent,floor,reply))
