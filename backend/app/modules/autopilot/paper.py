"""Cut-paper people in real clothes: a big head, a small body, thin stick arms and legs.

Every person is put together from an outfit, a hair style and a few extras, so each story can have its own cast.
"""
import math
from functools import lru_cache
from dataclasses import dataclass
from typing import Tuple

import numpy as np
import skia

INK=0xFF16131A
def paint(col,w=0,a=1.):
    p=skia.Paint(AntiAlias=True,Color=col)
    if w: p.setStyle(skia.Paint.kStroke_Style); p.setStrokeWidth(w); p.setStrokeCap(skia.Paint.kRound_Cap); p.setStrokeJoin(skia.Paint.kRound_Join)
    if a<1: p.setAlphaf(max(0,a))
    return p
def sh(col,k):
    t=255 if k>0 else 0; k=abs(k); return 0xFF000000|sum(round(((col>>s)&255)*(1-k)+t*k)<<s for s in(0,8,16))
def smooth(pts,close=True):
    "a soft line through points"
    n=len(pts); p=skia.Path(); g=(lambda i:pts[i%n]) if close else (lambda i:pts[max(0,min(n-1,i))]); p.moveTo(*pts[0])
    for i in range(n if close else n-1):
        a,b,c,d=g(i-1),g(i),g(i+1),g(i+2); p.cubicTo(b[0]+(c[0]-a[0])/6,b[1]+(c[1]-a[1])/6,c[0]-(d[0]-b[0])/6,c[1]-(d[1]-b[1])/6,c[0],c[1])
    if close: p.close()
    return p
def poly(pts,close=True): p=skia.Path(); p.addPoly([skia.Point(*q) for q in pts],close); return p
def line(c,pts,w,col=INK,a=1.): c.drawPath(smooth(pts,False) if len(pts)>2 else poly(pts,False),paint(col,w,a))
def oval(x,y,a,b): p=skia.Path(); p.addOval(skia.Rect.MakeLTRB(x-a,y-b,x+a,y+b)); return p
def box(x,y,w,h,r=0): p=skia.Path(); p.addRoundRect(skia.Rect.MakeXYWH(x,y,w,h),r,r); return p
def native(im):
    "the format the painter likes best: no alpha, no conversions"
    s=skia.Surface.MakeRaster(skia.ImageInfo.Make(im.width(),im.height(),skia.kN32_ColorType,skia.kOpaque_AlphaType)); s.getCanvas().drawImage(im,0,0); return s.makeImageSnapshot()
@lru_cache(None)
def weave(kind):
    "cloth, paper, leather or knit as a grey picture that lightens and darkens"
    g=np.random.default_rng(4); n=256; y,x=np.mgrid[:n,:n]; r=g.normal(size=(n,n)); f=np.fft.fft2(r); k=np.hypot(np.fft.fftfreq(n)[:,None],np.fft.fftfreq(n)[None]); big=np.real(np.fft.ifft2(f*np.exp(-(k*22)**2))); big/=big.std()
    if kind=='cloth': v=.5*np.sin(x*np.pi/2)*np.sin(y*np.pi/2)+.35*r+.55*big
    elif kind=='denim': v=.8*np.sin((x+y)*np.pi/3)+.5*r+.6*big
    elif kind=='knit': v=1.1*np.sin(x*np.pi/8)*np.abs(np.sin(y*np.pi/8+np.abs(np.sin(x*np.pi/8))))+.3*r+.3*big
    elif kind=='leather': m=np.real(np.fft.ifft2(f*(np.exp(-(k*6)**2)-np.exp(-(k*14)**2)))); v=1.1*m/m.std()+.5*big
    else: v=.45*r+.6*big
    v=np.clip(128+v*22,0,255).astype(np.uint8); a=np.dstack([v,v,v,np.full_like(v,255)]); return native(skia.Image.fromarray(a.copy(order='C'),colorType=skia.kRGBA_8888_ColorType))
def tex(c,path,kind,k=.55):
    p=skia.Paint(AntiAlias=True,Alphaf=k,BlendMode=skia.BlendMode.kOverlay); p.setShader(weave(kind).makeShader(skia.TileMode.kRepeat,skia.TileMode.kRepeat,skia.SamplingOptions(skia.FilterMode.kLinear))); c.drawPath(path,p)
def cloth(c,path,col,kind='cloth',inside=None,w=9,light=True,k=.6):
    "fill, pattern, folds of light, weave, ink edge"
    b=path.getBounds(); c.save(); c.clipPath(path,True); c.drawPath(path,paint(col))
    if inside: inside(c)
    tex(c,path,kind,k)
    if light:
        q=skia.Paint(AntiAlias=True); q.setShader(skia.GradientShader.MakeLinear([(b.left(),b.top()),(b.right(),b.bottom())],[0x38FFFFFF,0x00FFFFFF,0x00000000,0x66000018],[0,.35,.6,1])); c.drawPath(path,q)
        e=skia.Path(path); e.offset(-9,-7); d=skia.Op(path,e,skia.PathOp.kDifference_PathOp); c.drawPath(d,paint(0xFF0A0614,0,.24)) if d else 0
    c.restore(); c.drawPath(path,paint(INK,w))
def stitch(c,pts,col,w=3.2,a=.8):
    p=paint(col,w,a); p.setPathEffect(skia.DashPathEffect.Make([10,7],0)); c.drawPath(smooth(pts,False) if len(pts)>2 else poly(pts,False),p)
def button(c,x,y,r,col): c.drawCircle(x,y,r,paint(col)); c.drawCircle(x,y,r,paint(INK,3.5)); [c.drawCircle(x+d,y,1.9,paint(INK)) for d in(-3,3)]; c.drawCircle(x-r*.3,y-r*.35,r*.25,paint(0xFFFFFFFF,0,.7))
def pocket(c,x,y,w,h,col,flap=True):
    c.drawPath(box(x,y,w,h,8),paint(sh(col,-.08))); c.drawPath(box(x,y,w,h,8),paint(sh(col,-.55),5)); stitch(c,[(x+7,y+h-8),(x+w-7,y+h-8)],sh(col,.45))
    if flap: f=poly([(x-4,y-5),(x+w+4,y-5),(x+w+2,y+17),(x+w/2,y+27),(x-2,y+17)]); c.drawPath(f,paint(sh(col,.06))); c.drawPath(f,paint(sh(col,-.6),5)); button(c,x+w/2,y+13,5,0xFFE0B860)
# ---- colours
SKIN=0xFFF8EFE3


@dataclass(frozen=True)
class Person:
    outfit: str = "shirt"
    color: int = 0xFFB23A2E
    hair: str = "short"
    hair_color: int = 0xFF3A2A1E
    extras: Tuple[str, ...] = ()
    wide: float = 1.0


EXTRAS = ("glasses", "moustache", "beard", "stubble", "lashes")
COLORS = {"red": 0xFFB23A2E, "blue": 0xFF2F5FA8, "navy": 0xFF27406F, "green": 0xFF3F7A45, "teal": 0xFF14766E, "yellow": 0xFFDDA92E, "orange": 0xFFD9692B,
          "purple": 0xFF7A3F95, "pink": 0xFFD9688F, "brown": 0xFF7A4B2A, "tan": 0xFFC29A62, "black": 0xFF2B2933, "gray": 0xFF77757F, "white": 0xFFEDE8DC}
HAIR_COLORS = {"black": 0xFF2B211C, "brown": 0xFF5A3420, "ginger": 0xFFC0682B, "blond": 0xFFDDB45A, "gray": 0xFF8F8C88, "white": 0xFFDAD7D0, "red": 0xFF6B2F1E}
# brows inner, outer, eye open, pupil, mouth curve, mouth open, width, lids lowered
MOOD={'calm':(0,0,1,1,.35,0,.8,.12),'happy':(-6,-2,1,1.05,1,.45,1.1,.05),'smug':(4,-12,.9,1,.9,0,1,.38),'shock':(-22,-18,1.28,.62,-.1,1,.62,0),'sad':(-18,12,.95,1.1,-.9,0,.85,.2),'angry':(18,-12,.9,.9,-.7,.2,1,.22),'blank':(0,0,1,.72,0,0,.6,.0),'scared':(-20,4,1.2,.6,-.6,.45,1,0),'bored':(4,6,.9,1,-.25,0,.7,.5)}
def mix(a,b,u): u=max(0,min(1,u)); return tuple(x+(y-x)*u for x,y in zip(MOOD[a],MOOD[b]))
def ik(s,h,a,b,side):
    dx,dy=h[0]-s[0],h[1]-s[1]; d=max(1,math.hypot(dx,dy)); m=min(d,(a+b)*.995); h=(s[0]+dx/d*m,s[1]+dy/d*m); al=(a*a-b*b+m*m)/2/m; q=math.sqrt(max(0,a*a-al*al)); ux,uy=dx/d,dy/d; o=[(s[0]+ux*al-uy*q*z,s[1]+uy*al+ux*q*z) for z in(-1,1)]; return max(o,key=lambda e:side*e[0]+.25*e[1]),h
def hand(c,x,y,a,shape='open',s=1.):
    "a small black hand on a stick arm"
    c.save(); c.translate(x,y); c.rotate(a); c.scale(s,s); B=0xFF1B1820; G=0xFF5E5868
    F={'open':[(-13,31,-9),(-3,37,-2),(8,35,5)],'point':[(-10,46,-2)],'fist':[],'hold':[]}[shape]
    for fx,l,d in F: line(c,[(fx*.6,4),(fx+d,l)],12,B)
    if shape in('open','point'): line(c,[(-10,4),(-29,13)],12,B)
    if shape=='hold': line(c,[(-8,4),(-22,16),(-10,24)],11,B)
    c.drawPath(oval(0,8,20,21),paint(B))
    for fx,l,d in F: line(c,[(fx*.8-3,20),(fx+d-3,l-2)],2.6,G,.9)
    if shape in('fist','hold'): [line(c,[(k*9-3,17),(k*9-2,25)],2.8,G,.9) for k in(-1,0,1)]
    line(c,[(-10,0),(-3,-5)],4,G,.9); c.restore()
def stick(c,pts,w=15):
    "straight bones with a round joint"
    for p,q in zip(pts,pts[1:]): line(c,[p,q],w,0xFF1B1820)
    for p,q in zip(pts,pts[1:]): d=max(1,math.dist(p,q)); n=(-(q[1]-p[1])/d,(q[0]-p[0])/d); n=n if n[0]<0 else (-n[0],-n[1]); line(c,[(p[0]+n[0]*w*.2,p[1]+n[1]*w*.2),(q[0]+n[0]*w*.2,q[1]+n[1]*w*.2)],w*.17,0xFF6A6476,.9)
# ---- clothes drawn on the front of the body
def body_(W,H): return smooth([(-W*.40,-H),(0,-H-10),(W*.40,-H),(W*.50,-H*.55),(W*.53,-H*.1),(W*.44,4),(0,12),(-W*.44,4),(-W*.53,-H*.1),(-W*.50,-H*.55)])
def lapels(c,W,H,col,length=.30,w=6):
    for s in(-1,1):
        q=poly([(s*W*.07,-H-8),(s*W*.30,-H-2),(s*W*.29,-H*.60),(s*W*.02,-H*length),(s*W*.10,-H*.62)]); cloth(c,q,sh(col,-.24 if col!=0xFF2B2933 else .14),'cloth',w=w)
def front(c,W,H,col,kind='cloth',inside=None,bottom=14):
    for s in(-1,1):
        p=smooth([(s*W*.14,-H-4),(s*W*.41,-H+2),(s*W*.51,-H*.55),(s*W*.54,-H*.05),(s*W*.45,bottom),(0,bottom),(0,-H*.30),(s*W*.10,-H*.55)]); cloth(c,p,col,kind,inside)
def necktie(c,H,col,stripes=0):
    cloth(c,poly([(-13,-H+4),(13,-H+4),(19,-H*.42),(0,-H*.33),(-19,-H*.42)]),col,'cloth',(lambda c:[line(c,[(-40,-H+k*26),(40,-H+k*26-34)],7,stripes) for k in range(10)]) if stripes else None,w=6)
def d_jacket(c,W,H,col):
    def plaid(c):
        for k in range(-5,6): c.drawRect(skia.Rect.MakeXYWH(k*44-9,-H-20,18,H+50),paint(0xFF5A1713,0,.55)); c.drawRect(skia.Rect.MakeXYWH(k*44+12,-H-20,4,H+50),paint(0xFFF2C14E,0,.8))
        for k in range(9): c.drawRect(skia.Rect.MakeXYWH(-W,-H+k*44-9,2*W,18),paint(0xFF5A1713,0,.5)); c.drawRect(skia.Rect.MakeXYWH(-W,-H+k*44+12,2*W,4),paint(0xFFF2C14E,0,.7))
        line(c,[(0,-H),(0,20)],4,INK,.8); [button(c,0,-H+50+k*58,6.5,0xFFEFE6D2) for k in range(5)]
    cloth(c,body_(W,H),0xFFB23A2E if col!=COLORS['red'] else 0xFF3E6FA8,'cloth',plaid)
    for s in(-1,1):
        p=smooth([(s*W*.16,-H-6),(s*W*.42,-H+2),(s*W*.53,-H*.55),(s*W*.57,-H*.05),(s*W*.47,16),(s*W*.27,14),(s*W*.24,-H*.4)]); cloth(c,p,col,'leather'); line(c,[(s*W*.25,-H*.38),(s*W*.285,8)],6,0xFFC9B98F); stitch(c,[(s*W*.33,-H*.9),(s*W*.345,0)],sh(col,.45))
        cloth(c,poly([(s*W*.06,-H-12),(s*W*.38,-H-4),(s*W*.33,-H*.68),(s*W*.17,-H*.78)]),sh(col,-.15),'leather',w=7); c.drawPath(box(s*W*.42-26,-H*.32,48,9,3),paint(0xFFC9B98F)); c.drawPath(box(s*W*.42-26,-H*.32,48,9,3),paint(INK,3))
def d_blazer(c,W,H,col):
    cloth(c,body_(W,H),0xFFF6F1E7,'cloth',lambda c:[line(c,[(0,-H*.9+k*24),(14*(1 if k%2 else -1),-H*.9+k*24+14)],6,0xFFD9CDBA) for k in range(7)])
    front(c,W,H,col,'cloth',lambda c:[c.drawRect(skia.Rect.MakeXYWH(-W+k*17,-H-20,2,H+60),paint(sh(col,.7),0,.35)) for k in range(40)]); lapels(c,W,H,col)
    button(c,0,-H*.20,8,0xFFE9C46A); button(c,0,-H*.08,8,0xFFE9C46A); c.drawPath(box(-W*.40,-H*.60,62,24,4),paint(0xFFE9C46A)); c.drawPath(box(-W*.40,-H*.60,62,24,4),paint(INK,4)); [line(c,[(-W*.40+9+k*12,-H*.60+12),(-W*.40+16+k*12,-H*.60+12)],4) for k in range(4)]
    for a in np.linspace(-1.35,1.35,8): c.drawCircle(math.sin(a)*W*.17,-H+6+math.cos(a)*26,7.5,paint(0xFFFFFFFF)); c.drawCircle(math.sin(a)*W*.17,-H+6+math.cos(a)*26,7.5,paint(INK,3))
def d_suit(c,W,H,col):
    cloth(c,body_(W,H),0xFFF1EEE6,'cloth'); necktie(c,H,0xFFA3242F if col!=COLORS['red'] else 0xFF2F4F8F,0xFFE0B860); front(c,W,H,col,'cloth',lambda c:[c.drawRect(skia.Rect.MakeXYWH(-W+k*19,-H-20,2,H+60),paint(0xFFFFFFFF,0,.13)) for k in range(36)]); lapels(c,W,H,col)
    [button(c,0,-H*(.20-.13*k),8,sh(col,-.5)) for k in(0,1)]; cloth(c,poly([(W*.20,-H*.60),(W*.36,-H*.60),(W*.34,-H*.69),(W*.28,-H*.64),(W*.23,-H*.71)]),0xFFF6F1E7,'cloth',w=5)
def d_lab(c,W,H,col):
    cloth(c,body_(W,H),sh(col,.1) if col!=COLORS['white'] else 0xFF7FA8C9,'cloth'); necktie(c,H,0xFF2F4F8F); front(c,W,H,0xFFF3F1EA,'cloth',bottom=54); lapels(c,W,H,0xFFF3F1EA)
    pocket(c,W*.17,-H*.64,58,58,0xFFF3F1EA,False); [line(c,[(W*.17+14+k*14,-H*.64+4),(W*.17+14+k*14,-H*.64-22)],8,q) for k,q in enumerate((0xFFC0392B,0xFF2F5FA8,0xFF2B2933))]; [button(c,0,-H*.22+k*50,7,0xFFD7D2C4) for k in range(3)]; [pocket(c,s*W*.30-31,-H*.16,62,54,0xFFF3F1EA,False) for s in(-1,1)]
def d_coat(c,W,H,col):
    cloth(c,body_(W,H),0xFFEDE9DF,'cloth'); necktie(c,H,0xFF7C1F2B,0xFFE0B860)
    for s in(-1,1):
        p=smooth([(s*W*.14,-H-4),(s*W*.43,-H),(s*W*.55,-H*.55),(s*W*.60,0),(s*W*.56,60),(s*W*.02,56),(-s*W*.04,-H*.33),(s*W*.10,-H*.6)]); cloth(c,p,col,'cloth')
        q=poly([(s*W*.06,-H-14),(s*W*.40,-H-4),(s*W*.44,-H*.74),(s*W*.30,-H*.68),(s*W*.02,-H*.33),(s*W*.11,-H*.66)]); cloth(c,q,sh(col,.14),'cloth',w=7); stitch(c,[(s*W*.27,-H*.64),(s*W*.07,-H*.40)],sh(col,-.4)); [button(c,s*W*.12,-H*.12+k*62,9,0xFF5A3A20) for k in(0,1)]
    cloth(c,box(-W*.60,-H*.29,W*1.2,32,6),sh(col,-.14),'cloth',w=7); c.drawPath(box(-22,-H*.29-5,44,42,6),paint(0xFF5A3A20,9)); c.drawPath(box(-22,-H*.29-5,44,42,6),paint(0xFFD8B46A,4)); [pocket(c,s*W*.33-31,-H*.03,62,40,col,False) for s in(-1,1)]
def d_vest(c,W,H,col):
    under=0xFFD9692B if col!=COLORS['orange'] else 0xFF2F5FA8
    cloth(c,body_(W,H),under,'knit',lambda c:[c.drawRect(skia.Rect.MakeXYWH(-W,-H+k*62,2*W,24),paint(0xFFF3E2C4,0,.95)) for k in range(7)],k=.9)
    for s in(-1,1):
        p=smooth([(s*W*.13,-H-4),(s*W*.40,-H),(s*W*.47,-H*.72),(s*W*.56,-H*.4),(s*W*.56,0),(s*W*.44,14),(s*W*.18,12),(s*W*.16,-H*.5)]); cloth(c,p,col,'paper',lambda c:[(line(c,[(-W,-H+34+k*58),(W,-H+34+k*58)],6,sh(col,-.45),.9),line(c,[(-W,-H+48+k*58),(W,-H+48+k*58)],13,sh(col,.4),.40)) for k in range(7)]); line(c,[(s*W*.16,-H*.9),(s*W*.175,6)],6,0xFFE8E2D2)
    cloth(c,smooth([(-W*.24,-H+14),(-W*.26,-H-26),(0,-H-34),(W*.26,-H-26),(W*.24,-H+14),(0,-H+26)]),sh(col,-.2),'paper',w=8)
def uniform(c,W,H,col):
    cloth(c,body_(W,H),col,'cloth'); line(c,[(0,-H+20),(0,-44)],4,INK,.8); [button(c,0,-H+66+k*52,6.5,0xFFE0B860) for k in range(4)]
    for s in(-1,1): cloth(c,poly([(0,-H+34),(s*W*.10,-H-14),(s*W*.30,-H-2),(s*W*.22,-H+46)]),sh(col,.1),'cloth',w=6); pocket(c,s*W*.26-34,-H*.64,68,62,col)
    cloth(c,box(-W*.54,-40,W*1.08,34,4),0xFF17171C if col==COLORS['navy'] else 0xFF5A3A20,'leather',w=7); c.drawPath(box(-22,-42,44,38,5),paint(0xFFE0B860)); c.drawPath(box(-22,-42,44,38,5),paint(INK,5)); [cloth(c,box(x,-46,34,52,6),0xFF24242C if col==COLORS['navy'] else 0xFF6B4A2C,'leather',w=5) for x in(-W*.47,W*.31)]
def star(c,x,y,r): st=poly([(x+(r if k%2==0 else r*.46)*math.sin(k*math.pi/5),y-(r if k%2==0 else r*.46)*math.cos(k*math.pi/5)) for k in range(10)]); c.drawPath(st,paint(INK,r*.34)); c.drawPath(st,paint(0xFFF2C14E))
def d_police(c,W,H,col):
    uniform(c,W,H,COLORS['navy']); cloth(c,poly([(-11,-H+22),(11,-H+22),(15,-H*.45),(0,-H*.37),(-15,-H*.45)]),0xFF11151F,'cloth',w=5); star(c,W*.27,-H*.79,26)
def d_soldier(c,W,H,col):
    uniform(c,W,H,col); [(c.drawRect(skia.Rect.MakeXYWH(-W*.40+k*24,-H*.83,20,24),paint(q)),c.drawRect(skia.Rect.MakeXYWH(-W*.40+k*24,-H*.83,20,24),paint(INK,3)),c.drawCircle(-W*.40+k*24+10,-H*.83+36,10,paint(0xFFE0B860)),c.drawCircle(-W*.40+k*24+10,-H*.83+36,10,paint(INK,3))) for k,q in enumerate((0xFFB23A2E,0xFF2F5FA8,0xFFEDE8DC))]; [cloth(c,poly([(s*W*.20,-H-8),(s*W*.50,-H+6),(s*W*.50,-H+26),(s*W*.22,-H+14)]),0xFFE0B860,'cloth',w=5) for s in(-1,1)]
def d_shirt(c,W,H,col):
    cloth(c,body_(W,H),col,'cloth',lambda c:[line(c,[(-W*.44,-H*.3+k*30),(-W*.30,-H*.33+k*30)],4,sh(col,-.4),.5) for k in range(3)]); cloth(c,smooth([(-W*.20,-H-2),(0,-H+24),(W*.20,-H-2),(W*.13,-H-12),(0,-H+6),(-W*.13,-H-12)]),sh(col,-.25),'cloth',w=6); stitch(c,[(-W*.50,-10),(0,0),(W*.50,-10)],sh(col,.5)); pocket(c,W*.14,-H*.68,64,62,col,False)
def d_prison(c,W,H,col):
    cloth(c,body_(W,H),0xFFEDE8DC,'cloth',lambda c:[c.drawRect(skia.Rect.MakeXYWH(-W,-H-6+k*52,2*W,26),paint(0xFF2B2933,0,.95)) for k in range(8)]); line(c,[(0,-H+10),(0,0)],4,INK,.8); [button(c,0,-H+44+k*58,6.5,0xFFEFE6D2) for k in range(5)]; c.drawPath(box(W*.08,-H*.70,86,38,4),paint(0xFFFFFFFF)); c.drawPath(box(W*.08,-H*.70,86,38,4),paint(INK,5)); [line(c,[(W*.08+16+k*18,-H*.70+10),(W*.08+16+k*18,-H*.70+28)],6) for k in range(4)]
def d_royal(c,W,H,col):
    cloth(c,body_(W,H),0xFFE9DFC6,'cloth',lambda c:[line(c,[(-60,-H+20+k*40),(0,-H+44+k*40),(60,-H+20+k*40)],7,0xFFE0B860) for k in range(8)]); [button(c,0,-H+58+k*50,8,0xFFE0B860) for k in range(5)]
    for s in(-1,1):
        p=smooth([(s*W*.20,-H-8),(s*W*.46,-H),(s*W*.60,-H*.5),(s*W*.70,40),(s*W*.30,54),(s*W*.20,-H*.4)]); cloth(c,p,col,'cloth'); e=smooth([(s*W*.13,-H-8),(s*W*.27,-H-4),(s*W*.30,-H*.4),(s*W*.37,54),(s*W*.20,54),(s*W*.15,-H*.4)]); cloth(c,e,0xFFF8F5EC,'paper',lambda c:[line(c,[(s*W*(.22+.012*k),-H+24+k*46),(s*W*(.22+.012*k),-H+38+k*46)],8,0xFF2B2933) for k in range(8)],w=7)
    cloth(c,smooth([(-W*.46,-H+10),(-W*.30,-H-22),(0,-H-10),(W*.30,-H-22),(W*.46,-H+10),(W*.26,-H+44),(0,-H+34),(-W*.26,-H+44)]),0xFFF8F5EC,'paper',lambda c:[line(c,[(x,-H+6),(x,-H+20)],8,0xFF2B2933) for x in(-80,-44,44,80)],w=8); cloth(c,box(-W*.50,-70,W,30,4),0xFFE0B860,'leather',w=7)
def d_worker(c,W,H,col):
    cloth(c,body_(W,H),0xFFEDE8DC if col!=COLORS['white'] else 0xFFB23A2E,'cloth',lambda c:[c.drawRect(skia.Rect.MakeXYWH(-W,-H+k*40,2*W,8),paint(0xFFB23A2E,0,.7)) for k in range(9)])
    cloth(c,smooth([(-W*.30,-H*.70),(W*.30,-H*.70),(W*.36,-H*.40),(W*.55,-H*.34),(W*.54,0),(W*.44,10),(-W*.44,10),(-W*.54,0),(-W*.55,-H*.34),(-W*.36,-H*.40)]),col,'denim'); [cloth(c,poly([(s*W*.16,-H*.70),(s*W*.30,-H*.72),(s*W*.38,-H-2),(s*W*.24,-H-8)]),col,'denim',w=7) for s in(-1,1)]; [button(c,s*W*.23,-H*.66,9,0xFFE0B860) for s in(-1,1)]; pocket(c,-52,-H*.58,104,72,col,False); stitch(c,[(-W*.50,-20),(0,-8),(W*.50,-20)],sh(col,.5))
def d_dress(c,W,H,col):
    p=smooth([(-W*.38,-H),(0,-H-10),(W*.38,-H),(W*.40,-H*.55),(W*.62,-10),(W*.66,60),(0,76),(-W*.66,60),(-W*.62,-10),(-W*.40,-H*.55)])
    def dots(c):
        for j in range(8):
            for i in range(-5,6): c.drawCircle(i*46+(j%2)*23,-H+16+j*48,7,paint(0xFFFFFFFF,0,.75))
        [line(c,[(x*.55,-H*.45),(x,70)],9,sh(col,-.35),.35) for x in(-110,-45,30,100)]
    cloth(c,p,col,'cloth',dots); cloth(c,box(-W*.44,-H*.52,W*.88,30,6),sh(col,-.4),'cloth',w=7); cloth(c,smooth([(-W*.30,-H-2),(0,-H-16),(W*.30,-H-2),(W*.16,-H+38),(0,-H+22),(-W*.16,-H+38)]),0xFFF6F1E7,'cloth',w=6)
OUTFITS={'jacket':d_jacket,'blazer':d_blazer,'suit':d_suit,'lab coat':d_lab,'trench coat':d_coat,'vest':d_vest,'police':d_police,'soldier':d_soldier,'shirt':d_shirt,'prison':d_prison,'royal':d_royal,'worker':d_worker,'dress':d_dress}
# what the arms and feet wear: sleeve colour, cloth, shoe
def wear(p):
    sleeve={'vest':0xFFD9692B if p.color!=COLORS['orange'] else 0xFF2F5FA8,'police':COLORS['navy'],'lab coat':0xFFF3F1EA,'prison':0xFFEDE8DC,'worker':0xFFEDE8DC if p.color!=COLORS['white'] else 0xFFB23A2E}.get(p.outfit,p.color)
    shoe={'blazer':0xFF8E2540,'dress':0xFF8E2540,'jacket':0xFFD8D2C4,'vest':0xFFEDEDED,'shirt':0xFFEDEDED,'suit':0xFF17171C,'police':0xFF17171C}.get(p.outfit,0xFF4B2C1C)
    return sleeve,{'jacket':'leather','vest':'knit','worker':'denim'}.get(p.outfit,'cloth'),shoe
# ---- hair and hats
def strands(c,pts,col,n,l,a,w=5):
    for k in range(n): u=k/(n-1); i=u*(len(pts)-1); j=min(len(pts)-2,int(i)); f=i-j; x=pts[j][0]*(1-f)+pts[j+1][0]*f; y=pts[j][1]*(1-f)+pts[j+1][1]*f; line(c,[(x,y),(x+l*.4*math.sin(a+u*2),y+l*.5),(x+l*.2*math.cos(k),y+l)],w,col,.55)
LONG=('bob','bun','long')
def hair_back(c,p):
    if p.hair in('bob','long'): d=70 if p.hair=='long' else 0; cloth(c,smooth([(-178,-70),(-120,-200),(0,-232),(120,-200),(178,-70),(192,60),(172,150+d),(110,120+d),(0,60),(-110,120+d),(-172,150+d),(-192,60)]),p.hair_color,'paper')
    if p.hair=='bun': cloth(c,oval(0,-236,62,56),p.hair_color,'paper',lambda c:[line(c,[(-50+k*26,-280),(-30+k*20,-200)],5,sh(p.hair_color,-.5),.5) for k in range(5)])
    if p.hair=='curly': [cloth(c,oval(166*math.sin(a),-60-150*math.cos(a),58,54),p.hair_color,'knit',w=10) for a in np.linspace(-1.9,1.9,11)]
def sides(c,col,y=0): cloth(c,smooth([(-172,0+y),(-178,-70),(-120,-106),(120,-106),(178,-70),(172,0+y),(150,-50),(0,-84),(-150,-50)]),col,'paper')
def hair(c,p,t,j):
    h,col=p.hair,p.hair_color; dk,lt=sh(col,-.45),sh(col,.35)
    if h in('bald',):
        [cloth(c,smooth([(s*176,-60),(s*184,0),(s*170,50),(s*152,10),(s*154,-50)]),col,'paper',w=8) for s in(-1,1)]; line(c,[(-70,-168),(-30,-180)],12,0xFFFFFFFF,.7)
    elif h=='messy':
        q=smooth([(-166,-26),(-176,-96),(-148,-168),(-96,-206),(-62,-236+j),(-30,-210),(14,-240+j),(40,-212),(92,-226+j),(104,-196),(150,-150),(174,-84),(160,-22),(138,-64),(112,-112),(60,-98),(34,-126),(-10,-100),(-52,-130),(-104,-96),(-136,-66)]); cloth(c,q,col,'paper',lambda c:strands(c,[(-150,-170),(-60,-215),(60,-215),(150,-160)],dk,15,80,.3)); [line(c,[(x,-196),(x+22,-160)],8,lt,.8) for x in(-96,-20,62)]
    elif h=='short':
        q=smooth([(-168,0),(-180,-90),(-130,-190),(-30,-226),(70,-218),(150,-160),(180,-80),(168,0),(150,-60),(120,-104),(20,-118),(-80,-92),(-140,-60)]); cloth(c,q,col,'paper',lambda c:strands(c,[(-150,-150),(-40,-210),(70,-205),(160,-130)],dk,13,90,.9)); line(c,[(-96,-160),(-30,-194),(40,-196)],12,lt,.7)
    elif h in LONG:
        q=smooth([(-182,30),(-186,-80),(-130,-196),(0,-236),(130,-196),(186,-80),(182,30),(152,-30),(120,-92),(20,-120),(-70,-60),(-140,-20)]); cloth(c,q,col,'paper',lambda c:strands(c,[(-160,-140),(-40,-215),(70,-210),(165,-130)],dk,14,110,.8)); line(c,[(-118,-150),(-50,-192),(24,-202)],13,lt,.8)
    elif h=='curly': [cloth(c,oval(x,y+j*.3,46,42),col,'knit',w=9) for x,y in((-136,-96),(-90,-142),(-34,-160),(30,-162),(88,-144),(136,-98))]
    elif h=='beanie':
        sides(c,col,-30); k=0xFF7A2F8F if p.color!=COLORS['purple'] else 0xFFB23A2E; cloth(c,smooth([(-172,-92),(-160,-180),(-80,-238),(0,-250),(80,-238),(160,-180),(172,-92),(0,-112)]),k,'knit',k=1.)
        cloth(c,smooth([(-182,-84),(-176,-132),(0,-158),(176,-132),(182,-84),(0,-106)]),sh(k,.18),'knit',lambda c:[line(c,[(x,-150),(x*1.02,-80)],5,sh(k,-.3),.8) for x in range(-170,180,22)],k=1.); c.save(); c.translate(6,-262+j); [line(c,[(0,0),(34*math.cos(a),34*math.sin(a))],15) for a in np.linspace(0,6.28,15)]; [line(c,[(0,0),(32*math.cos(a),32*math.sin(a))],7,0xFFF3E2C4) for a in np.linspace(0,6.28,15)]; c.restore()
    elif h=='fedora':
        sides(c,col); cloth(c,smooth([(-150,-104),(-140,-210),(-78,-262),(-8,-238),(70,-264),(140,-206),(150,-104),(0,-90)]),0xFF5B4A3A,'cloth'); cloth(c,smooth([(-152,-108),(-149,-148),(0,-136),(149,-148),(152,-108),(0,-94)]),0xFF2A1D17,'cloth',w=6); cloth(c,smooth([(-236,-108),(-150,-124),(0,-106),(150,-124),(236,-108),(200,-72),(0,-64),(-200,-72)]),0xFF6A5744,'cloth')
    elif h=='top hat':
        sides(c,col); cloth(c,smooth([(-118,-100),(-128,-330),(-60,-346),(60,-346),(128,-330),(118,-100),(0,-90)]),0xFF26232C,'cloth'); cloth(c,smooth([(-122,-108),(-123,-154),(0,-144),(123,-154),(122,-108),(0,-98)]),0xFF8E2540,'cloth',w=6); cloth(c,smooth([(-206,-118),(-120,-112),(0,-98),(120,-112),(206,-118),(178,-82),(0,-68),(-178,-82)]),0xFF26232C,'cloth')
    elif h in('police cap','officer cap'):
        k,b=(COLORS['navy'],0xFF15213C) if h=='police cap' else (p.color,sh(p.color,-.4)); sides(c,col,-10); cloth(c,smooth([(-214,-170),(-150,-232),(0,-262),(150,-232),(214,-170),(150,-130),(-150,-130)]),k,'cloth'); cloth(c,smooth([(-166,-92),(-162,-148),(0,-166),(162,-148),(166,-92),(0,-110)]),b,'cloth',w=7); cloth(c,smooth([(-150,-94),(0,-112),(150,-94),(120,-58),(0,-50),(-120,-58)]),0xFF111117,'leather'); line(c,[(-90,-88),(0,-98),(60,-94)],6,0xFFFFFFFF,.5); star(c,0,-190,34)
    elif h=='helmet':
        k=0xFF5C6B3C if p.outfit=='soldier' else 0xFFF2B92E; cloth(c,smooth([(-190,-60),(-176,-170),(-90,-238),(0,-252),(90,-238),(176,-170),(190,-60),(206,-44),(0,-84),(-206,-44)]),k,'leather'); line(c,[(-110,-190),(-40,-222)],14,sh(k,.5),.6); [line(c,[(s*168,-50),(s*150,70),(s*60,160)],11,0xFF5A3A20) for s in(-1,1)]
    elif h=='cap':
        sides(c,col,-20); k=p.color if p.outfit in('shirt','worker') else 0xFFB23A2E; cloth(c,smooth([(-170,-90),(-160,-180),(-80,-234),(0,-244),(80,-234),(160,-180),(170,-90),(0,-112)]),k,'cloth',lambda c:[line(c,[(0,-244),(x,-90)],4,sh(k,-.4),.8) for x in(-80,0,80)]); cloth(c,smooth([(-130,-104),(0,-122),(190,-110),(244,-70),(150,-62),(0,-76),(-120,-70)]),sh(k,-.25),'cloth'); button(c,0,-244,10,sh(k,-.2))
    elif h=='chef hat':
        sides(c,col,-10); [cloth(c,oval(x,y,76,66),0xFFF8F5EC,'cloth') for x,y in((-96,-256),(96,-256),(0,-290))]; cloth(c,smooth([(-152,-94),(-146,-230),(146,-230),(152,-94),(0,-108)]),0xFFF8F5EC,'cloth',lambda c:[line(c,[(x,-220),(x,-96)],4,0xFFBDB7A8,.8) for x in range(-120,130,40)])
    elif h=='crown':
        sides(c,col,20); g=0xFFE8B93C; cloth(c,smooth([(-146,-112),(-130,-210),(0,-236),(130,-210),(146,-112)]),0xFF8E2540,'cloth'); cloth(c,poly([(-158,-96),(-176,-236),(-98,-172),(-52,-262),(0,-178),(52,-262),(98,-172),(176,-236),(158,-96),(0,-82)]),g,'leather'); [(c.drawCircle(x,y,15,paint(q)),c.drawCircle(x,y,15,paint(INK,5)),c.drawCircle(x-4,y-5,4,paint(0xFFFFFFFF))) for x,y,q in((-110,-122,0xFFC0392B),(-38,-112,0xFF2F5FA8),(38,-112,0xFF3F9A5F),(110,-122,0xFFC0392B))]; [(c.drawCircle(x,y,13,paint(0xFFF8F5EC)),c.drawCircle(x,y,13,paint(INK,5))) for x,y in((-176,-240),(-52,-266),(52,-266),(176,-240))]
HAIRS=('messy','short','bob','long','bun','curly','bald','beanie','fedora','top hat','police cap','officer cap','helmet','cap','chef hat','crown')
LIFT={'beanie':-26,'police cap':-26,'officer cap':-26,'fedora':-12,'top hat':-14,'helmet':-34,'cap':-28,'chef hat':-22,'crown':-22}
def face(c,p,M,t,talk,look,turn,seed,wet):
    bi,bo,eo,pu,cu,op,wd,lid=M; sx=turn*34; gl=0xFFB0263F if 'lashes' in p.extras else 0xFF26232C; bc=sh(p.hair_color,-.25); ex=p.extras; blink=((t+seed*1.37)%3.3)<.11
    [c.drawImageRect(glow(0xFFFF6F61),skia.Rect.MakeLTRB(x+sx-44,18,x+sx+44,96),skia.SamplingOptions(skia.FilterMode.kLinear),skia.Paint(Alphaf=.50)) for x in(-98,98)]
    for s in(-1,1):
        x=s*58+sx; y=-20; rx=(40 if s*turn<=0 else 36)*(1+.05*(eo-1)); ry=45*eo; e=oval(x,y,rx,ry)
        if blink: line(c,[(x-rx,y+4),(x,y+12),(x+rx,y+4)],9); continue
        c.drawPath(e,paint(0xFFFFFFFF)); c.save(); c.clipPath(e,True); c.drawPath(oval(x,y-ry*.9,rx*1.3,ry*.7),paint(0xFF8A7FA0,0,.25)); px,py=x+look[0]*17+turn*6,y+look[1]*17+3; c.drawCircle(px,py,18*pu,paint(INK)); c.drawCircle(px+6*pu,py-7*pu,6*pu,paint(0xFFFFFFFF)); c.drawCircle(px-5*pu,py+7*pu,2.6*pu,paint(0xFFB9C4FF))
        if lid>.02: c.drawRect(skia.Rect.MakeLTRB(x-60,y-80,x+60,y-ry+2*ry*lid),paint(sh(SKIN,-.10))); line(c,[(x-60,y-ry+2*ry*lid),(x+60,y-ry+2*ry*lid)],8)
        c.restore(); c.drawPath(e,paint(INK,8))
        if 'lashes' in ex: [line(c,[(x+s*rx*.75,y-ry*.72+k*9),(x+s*(rx+19),y-ry*.95+k*12)],6) for k in(0,1)]
        if 'glasses' in ex: c.drawPath(oval(x,y+2,52,55),paint(gl,9))
        if 'stubble' in ex or 'moustache' in ex or 'beard' in ex: line(c,[(x-28,y+ry+12),(x,y+ry+19),(x+28,y+ry+11)],4,0xFF9A7B6A,.7)
        y-=12; line(c,[(x-s*30,y-58*eo**.5+bi),(x+s*4,y-70*eo**.5+(bi+bo)*.4),(x+s*36,y-58*eo**.5+bo)],22 if 'moustache' in ex or 'beard' in ex else 11 if 'lashes' in ex else 17); line(c,[(x-s*30,y-58*eo**.5+bi),(x+s*4,y-70*eo**.5+(bi+bo)*.4),(x+s*36,y-58*eo**.5+bo)],13 if 'moustache' in ex or 'beard' in ex else 4 if 'lashes' in ex else 9,bc)
    if 'glasses' in ex: line(c,[(-8+sx,-18),(8+sx,-18)],9,gl)
    nx=sx*1.35; n=smooth([(nx-4,2),(nx+14,24),(nx+20,40),(nx+2,48),(nx-16,40)],False); c.drawPath(oval(nx+3,33,19,15),paint(0xFFF0B79D,0,.55)); c.drawPath(n,paint(INK,6))
    if 'beard' in ex: cloth(c,smooth([(-178,-10),(-150,40),(-90,52),(sx-44,62),(sx,54),(sx+44,62),(90,52),(150,40),(178,-10),(182,110),(110,210),(0,232),(-110,210),(-182,110)]),p.hair_color,'paper',lambda c:strands(c,[(-160,40),(-70,70),(70,70),(160,40)],sh(p.hair_color,-.4),17,110,.4),w=8)
    mx,my=sx*1.1,88; op=max(op,talk); w=46*wd*(1-.25*op*(talk>0)); m=skia.Path()
    if 'stubble' in ex: [c.drawCircle(mx+x,my+y,2.3,paint(sh(p.hair_color,-.25),0,.75)) for k in range(70) for x,y in [((k*37%190)-95,(k*53%74)-24)] if abs(x)>w*.95 or y>30*op+14 or y<-12]
    if op>.08:
        h=12+46*op; m.moveTo(mx-w,my-cu*9); m.quadTo(mx,my-5-(6 if cu<0 else -3),mx+w,my-cu*9); m.cubicTo(mx+w*.9,my+h*1.1,mx-w*.9,my+h*1.1,mx-w,my-cu*9); m.close(); c.drawPath(m,paint(0xFF5A1020)); c.save(); c.clipPath(m,True); c.drawPath(oval(mx,my+h*.95,w*.72,h*.42),paint(0xFFE8606E)); c.drawPath(box(mx-w,my-18,2*w,26,6),paint(0xFFFFFFFF)); c.restore(); c.drawPath(m,paint(0xFFB0263F if 'lashes' in ex else INK,11 if 'lashes' in ex else 8)); c.drawPath(m,paint(INK,4))
    else: line(c,[(mx-w*.8,my-cu*8),(mx,my+cu*20),(mx+w*.8,my-cu*8)],14 if 'lashes' in ex else 9,0xFFB0263F if 'lashes' in ex else INK)
    if 'moustache' in ex:
        q=4*math.sin(t*9)*(talk>.1); cloth(c,smooth([(mx,62),(mx+44,54),(mx+92,78+q),(mx+108,110+q),(mx+62,102),(mx+20,92),(mx,86),(mx-20,92),(mx-62,102),(mx-108,110-q),(mx-92,78-q),(mx-44,54)]),p.hair_color,'paper',lambda c:[line(c,[(mx+x*.4,66),(mx+x,108)],4,sh(p.hair_color,-.4),.8) for x in range(-90,100,20)],w=7)
    if wet>0: # shiny with juice
        for k,(x,y) in enumerate(((-110,-50),(104,-64),(-70,70),(116,50),(-128,30),(60,128),(-34,134),(20,-96))):
            d=(t*22+k*17)%40*wet; p=smooth([(x,y+d-13),(x+10,y+d+5),(x,y+d+14),(x-10,y+d+5)]); c.drawPath(p,paint(0xFFF7E463,0,.85*wet)); c.drawPath(p,paint(0xFF9A7F14,3,.8*wet)); c.drawCircle(x-3,y+d+2,2.6,paint(0xFFFFFFFF,0,wet))
@lru_cache(None)
def glow(col):
    s=skia.Surface(128,128); s.getCanvas().drawPaint(skia.Paint(Shader=skia.GradientShader.MakeRadial((64,64),64,[col|0xFF000000,col&0xFFFFFF]))); return s.makeImageSnapshot()
def puppet(c,person,x,y,k=1.,t=0.,mood='calm',talk=0.,look=(0,0),turn=.35,flip=False,lean=0.,nod=0.,hands=((-190,-300),(190,-300)),shapes=('open','open'),step=0.,sq=1.,air=0.,wet=0.,seed=1,hold=None,shadow=.55,front=(True,True),legs=True):
    """x,y: where the feet stand. hands: places relative to the feet. step: paper feet that tap along."""
    p=person; sleeve,kind,shoe=wear(p); M=MOOD[mood] if isinstance(mood,str) else mood; W=250*p.wide; HIP=-318; H=300; BX,BY=.70,.76; G=lambda a,b:(a,b)
    c.save(); c.translate(x,y); c.scale(-k if flip else k,k)
    if shadow: [c.drawImageRect(glow(0xFF000008),skia.Rect.MakeLTRB(-w,-h,w,h),skia.SamplingOptions(skia.FilterMode.kLinear),skia.Paint(Alphaf=shadow*a*max(.3,1-air/400))) for w,h,a in((250,44,.8),(150,26,1))]
    c.translate(0,-air); c.scale(1/sq**.5,sq); c.rotate(lean*.35); r=math.sin(step)
    if legs:
        for s in(-1,1):
            lift=max(0,s*r)*62; f=(s*40+(20*s*r if step else 0),-20-lift); a_=(s*36,HIP+6); kn=((a_[0]+f[0])/2+lift*.45,(a_[1]+f[1])/2-lift*.2); stick(c,[a_,kn,f] if lift>2 else [a_,f],16)
            c.save(); c.translate(f[0],f[1]+6); c.rotate(-lift*.3); c.scale(.62,.62); q=smooth([(-26,-20),(6,-26),(28,-10),(66,-2),(78,14),(68,24),(-28,24),(-34,6)]); cloth(c,q,shoe,'leather',lambda c:c.drawRect(skia.Rect.MakeXYWH(-50,12,150,16),paint(0xFFFFFFFF if p.outfit in('jacket','vest','shirt') else sh(shoe,-.5))),w=11); c.restore()
    c.translate(0,HIP); c.rotate(lean); S=[]
    for i,s in enumerate((-1,1)):
        so=(s*W*.47*BX,(-H+52)*BY); ta=(hands[i][0],hands[i][1]-HIP); e,h=ik(so,ta,128,128,s); S.append((so,e,h,s))
    def arm(i):
        so,e,h,s=S[i]; an=math.degrees(math.atan2(h[1]-e[1],h[0]-e[0]))-90; stick(c,[so,e,h],15)
        m=(so[0]+(e[0]-so[0])*.46,so[1]+(e[1]-so[1])*.46); c.save(); c.translate(*so); c.rotate(math.degrees(math.atan2(m[1]-so[1],m[0]-so[0]))-90); l=math.dist(so,m); cloth(c,smooth([(-17,-10),(0,-20),(17,-10),(22,l),(0,l+5),(-22,l)]),sleeve,kind,lambda c:c.drawRect(skia.Rect.MakeXYWH(-40,l-11,80,20),paint(sh(sleeve,-.3))),w=8); c.restore()
        if hold and hold[0]==i and not hold[2]: c.save(); c.translate(*h); hold[1](c); c.restore()
        c.save(); c.translate(*h); fl=i==1; c.scale(-1 if fl else 1,1); hand(c,0,0,-an if fl else an,shapes[i],1.08); c.restore()
        if hold and hold[0]==i and hold[2]: c.save(); c.translate(*h); hold[1](c); c.restore()
    for i in(0,1): arm(i) if not front[i] else None
    c.save(); c.scale(BX,BY); OUTFITS[p.outfit](c,W,H,p.color); c.restore()
    c.save(); c.translate(0,-H*BY+10); c.rotate(nod-lean*.5+1.1*math.sin(t*2.1+seed)); c.drawPath(box(-30,-46,60,66,16),paint(INK)); c.drawPath(box(-23,-46,46,60,12),paint(sh(SKIN,-.18))); c.translate(0,-178); jig=6*math.sin(t*7+seed)*min(1,abs(r)+air/60+.15)
    hair_back(c,p); [cloth(c,oval(s*168-turn*16,4,26,36),SKIN,'paper',lambda c:line(c,[(s*172-turn*16,-12),(s*164-turn*16,4),(s*172-turn*16,18)],4,0xFFC99880),w=8) for s in(-1,1) if p.hair not in LONG]
    hd=smooth([(-150,-120),(-90,-186),(0,-202),(90,-186),(150,-120),(170,-10),(150,104),(84,172),(0,186),(-84,172),(-150,104),(-170,-10)]); cloth(c,hd,SKIN,'paper',w=11,k=.35); c.save(); c.clipPath(hd,True); face(c,p,M,t,talk,look,turn,seed,wet); c.restore(); c.save(); c.translate(0,LIFT.get(p.hair,0)); hair(c,p,t,jig); c.restore(); c.restore()
    for i in(0,1): arm(i) if front[i] else None
    c.restore()
