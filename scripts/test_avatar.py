# Smoke test for profile pictures + SSO. Run against a local server on :1997.

import httpx, io
from PIL import Image
B="http://localhost:1997"; ok=0; bad=0
def check(name, cond):
    global ok,bad
    print(("PASS " if cond else "FAIL ")+name); ok+=cond; bad+=(not cond)
c=httpx.Client(base_url=B)
r=c.post("/auth/signup",json={"display_name":"Ada Okafor","email":"ada@example.com","username":"ada","password":"Passw0rd!x"})
if r.status_code==400: r=c.post("/auth/login",json={"login":"ada","password":"Passw0rd!x"})
check("signup/login", r.status_code in (200,201))
check("access_token cookie set", "access_token" in c.cookies)
me=c.get("/auth/me").json(); check("me has avatar_url key", "avatar_url" in me)
im=Image.new("RGB",(1200,800),(92,93,226)); b=io.BytesIO(); im.save(b,"JPEG")
r=c.post("/auth/me/avatar",files={"file":("a.jpg",b.getvalue(),"image/jpeg")})
check("upload 200", r.status_code==200); url=r.json()["avatar_url"]; print("  url",url)
check("absolute webp url", url.startswith("http://localhost:1997/avatars/") and url.endswith(".webp"))
g=httpx.get(url); check("served", g.status_code==200 and g.headers["content-type"]=="image/webp")
check("256x256", Image.open(io.BytesIO(g.content)).size==(256,256))
check("cache header", "immutable" in g.headers.get("cache-control",""))
check("/auth/me returns url", c.get("/auth/me").json()["avatar_url"]==url)
check("/auth/session returns url", c.get("/auth/session").json()["user"]["avatar_url"]==url)
tok=c.cookies["access_token"]
check("bearer me", httpx.get(B+"/auth/me",headers={"Authorization":"Bearer "+tok}).json()["avatar_url"]==url)
# replace -> old deleted
im2=Image.new("RGBA",(300,600),(32,166,83,200)); b2=io.BytesIO(); im2.save(b2,"PNG")
url2=c.post("/auth/me/avatar",files={"file":("b.png",b2.getvalue(),"image/png")}).json()["avatar_url"]
check("replaced", url2!=url and httpx.get(url2).status_code==200)
check("old removed", httpx.get(url).status_code==404)
check("non-image rejected", c.post("/auth/me/avatar",files={"file":("x.jpg",b"hello","image/jpeg")}).status_code==400)
check("too big rejected", c.post("/auth/me/avatar",files={"file":("x.jpg",b"0"*(9*1024*1024),"image/jpeg")}).status_code==413)
check("anon rejected", httpx.post(B+"/auth/me/avatar",files={"file":("a.jpg",b.getvalue(),"image/jpeg")}).status_code==401)
check("path traversal 404", httpx.get(B+"/avatars/..%2Fetc%2Fpasswd").status_code==404)
check("bad scheme patch", c.patch("/auth/me",json={"avatar_url":"javascript:alert(1)"}).status_code==400)
check("profile patch", c.patch("/auth/me",json={"bio":"hi"}).json()["bio"]=="hi")
r=c.get("/login?next=http://localhost:8008/feed",follow_redirects=False)
check("?next= bounce for logged-in", r.status_code in (302,303,307) and "localhost:8008" in r.headers.get("location",""))
r=c.get("/login?next=https://evil.example.com/",follow_redirects=False)
check("evil next not followed", "evil" not in r.headers.get("location",""))
r=c.delete("/auth/me/avatar"); check("delete", r.status_code==200 and r.json()["avatar_url"] is None and httpx.get(url2).status_code==404)
h=httpx.get(B+"/").text; check("landing has profile UI", 'id="avatarFile"' in h and "/auth/me/avatar" in h)
print(ok,"passed",bad,"failed")
