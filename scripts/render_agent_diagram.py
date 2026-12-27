from PIL import Image, ImageDraw, ImageFont
from pathlib import Path

ROOT = Path(r".")
OUT = ROOT / "docs" / "智能体编排与交互方式.png"
S = 2
W, H = 2200 * S, 1600 * S
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)
FONT = r"C:\Windows\Fonts\msyh.ttc"
FONT_B = r"C:\Windows\Fonts\msyhbd.ttc"

def f(size, bold=False):
    return ImageFont.truetype(FONT_B if bold else FONT, size * S)

def wrap(text, max_chars):
    lines=[]
    for part in text.split("\n"):
        buf=""
        for ch in part:
            if ch == "\n":
                lines.append(buf); buf=""; continue
            if len(buf) >= max_chars:
                lines.append(buf); buf=""
            buf += ch
        if buf: lines.append(buf)
    return lines

def centered_text(box, text, size=26, color="#1F1F1F", bold=False, max_chars=16):
    x1,y1,x2,y2 = box
    lines = wrap(text, max_chars)
    font = f(size, bold)
    gap = int(size*0.25*S)
    heights = [d.textbbox((0,0), line, font=font)[3] for line in lines]
    total = sum(heights) + gap * max(0,len(lines)-1)
    y = y1 + (y2-y1-total)//2
    for line,h in zip(lines,heights):
        bb=d.textbbox((0,0),line,font=font)
        x=x1+(x2-x1-(bb[2]-bb[0]))//2
        d.text((x,y),line,font=font,fill=color)
        y += h+gap

def rect(x,y,w,h,fill,stroke="#1F4E79",width=3,r=18,label=None,bold=False,max_chars=16):
    box=(x*S,y*S,(x+w)*S,(y+h)*S)
    d.rounded_rectangle(box,radius=r*S,fill=fill,outline=stroke,width=width*S)
    if label: centered_text(box,label,26,bold=bold,max_chars=max_chars)

def line(points,color="#1F4E79",width=3,dashed=False,arrow=True,label=None,label_xy=None):
    pts=[(int(x*S),int(y*S)) for x,y in points]
    if dashed:
        for a,b in zip(pts[:-1],pts[1:]):
            import math
            dx=b[0]-a[0]; dy=b[1]-a[1]; dist=max(1,int(math.hypot(dx,dy))); ux=dx/dist; uy=dy/dist
            pos=0
            while pos<dist:
                e=min(pos+16*S,dist)
                d.line((a[0]+ux*pos,a[1]+uy*pos,a[0]+ux*e,a[1]+uy*e),fill=color,width=width*S)
                pos += 28*S
    else:
        d.line(pts,fill=color,width=width*S,joint="curve")
    if arrow and len(pts)>=2:
        import math
        a,b=pts[-2],pts[-1]
        dx=b[0]-a[0]; dy=b[1]-a[1]; dist=max(1,math.hypot(dx,dy)); ux=dx/dist; uy=dy/dist
        px=-uy; py=ux; L=16*S; B=8*S
        tip=b; left=(b[0]-ux*L+px*B,b[1]-uy*L+py*B); right=(b[0]-ux*L-px*B,b[1]-uy*L-py*B)
        d.polygon([tip,left,right],fill=color)
    if label and label_xy:
        d.text((label_xy[0]*S,label_xy[1]*S),label,font=f(22),fill=color)

def container(x,y,w,h,fill,stroke,title,color):
    d.rounded_rectangle((x*S,y*S,(x+w)*S,(y+h)*S),radius=18*S,fill=fill,outline=stroke,width=2*S)
    d.text(((x+15)*S,(y+12)*S),title,font=f(26,True),fill=color)

d.text((400*S,28*S),"运营星智能体系统：Supervisor 编排与 Agent 交互",font=f(34,True),fill="#1F4E79")
rect(60,150,300,110,"#DCE6F1",label="用户入口\nWeb 对话 / 人工配置",max_chars=12)
rect(430,125,1340,105,"#EEF4F8",stroke="#5B9BD5",label="共享 Graph State（全局状态）\n任务ID｜意图｜参数｜阶段｜计划｜结果｜审批",max_chars=38)
rect(480,280,430,150,"#E2F0D9",stroke="#548235",label="Supervisor 路由\n读取状态，选择 Flow\n单次受控路由",max_chars=18)
container(60,500,1050,420,"#F7FBFF","#5B9BD5","Insight Flow：分析类协作（共享状态 + 结构化协作产物）","#1F4E79")
rect(110,610,250,110,"#DCE6F1",stroke="#5B9BD5",label="Status\n任务 / 账号状态",max_chars=12)
rect(430,610,250,110,"#DCE6F1",stroke="#5B9BD5",label="Data\n运营 / 竞品数据",max_chars=12)
rect(110,780,250,110,"#E2F0D9",stroke="#70AD47",label="Content\n内容生成 / 改写",max_chars=12)
rect(430,780,250,110,"#E2F0D9",stroke="#70AD47",label="Analysis\n趋势 / 竞品分析",max_chars=12)
rect(780,680,270,150,"#FFF2CC",stroke="#BF9000",label="Advice Synth Agent\n汇总结果，生成建议",max_chars=13)
container(1170,500,960,420,"#FFFBF0","#BF9000","Task Flow：任务规划与执行边界（结构化状态传递）","#7F6000")
rect(1220,610,290,120,"#FFF2CC",stroke="#BF9000",label="Task Planner\n解析、补参、生成草案",max_chars=14)
rect(1600,610,290,120,"#FCE4D6",stroke="#C55A11",label="Browser Env\nProfile / CDP 预检",max_chars=14)
rect(1390,790,290,100,"#FFF2CC",stroke="#BF9000",label="计划校验\n确认 / 审批入口",max_chars=14)
container(60,1030,2070,310,"#F2F2F2","#7F7F7F","异步执行层（Agent 不直接驱动浏览器）","#404040")
rect(150,1140,270,110,"#FCE4D6",stroke="#C55A11",label="Scheduler\n扫描数据库到期任务",max_chars=12)
rect(550,1140,300,110,"#FCE4D6",stroke="#C55A11",label="Celery / Redis\n队列 / 锁",max_chars=12)
rect(980,1140,270,110,"#FCE4D6",stroke="#C55A11",label="Worker\n二次校验、重试、执行",max_chars=12)
rect(1380,1140,350,110,"#E2F0D9",stroke="#70AD47",label="Skill 执行层\nSelenium / CDP",max_chars=15)
rect(1850,1140,240,110,"#DCE6F1",stroke="#5B9BD5",label="数据库 / 审计 / SSE\n状态、结果回写",max_chars=12)

line([(360,205),(410,205),(410,355),(480,355)],label="输入",label_xy=(390,270))
line([(850,230),(850,280)],label="读写全局状态",label_xy=(865,245))
line([(690,430),(690,470),(480,470),(480,500)],label="路由",label_xy=(500,450))
line([(900,355),(980,355),(980,470),(1250,470),(1250,500)],label="路由",label_xy=(1000,450))
line([(360,665),(430,665)],color="#5B9BD5",label="状态结果",label_xy=(365,635))
line([(680,665),(730,665),(730,755),(780,755)],color="#70AD47",dashed=True)
line([(360,835),(720,835),(720,755),(780,755)],color="#70AD47",dashed=True)
line([(680,835),(730,835),(730,755)],color="#70AD47",dashed=True)
line([(1510,670),(1600,670)],color="#BF9000",dashed=True,label="计划状态",label_xy=(1515,640))
line([(1745,730),(1745,760),(1540,760),(1540,790)],color="#BF9000",dashed=True,label="预检结果",label_xy=(1755,750))
line([(1390,840),(1270,940),(285,940),(285,1140)],color="#C55A11",width=3,dashed=True,label="确认 / 审批后投递",label_xy=(900,955))
line([(420,1195),(550,1195)],color="#C55A11",width=3,dashed=True,label="任务消息",label_xy=(450,1165))
line([(850,1195),(980,1195)],color="#C55A11",width=3,dashed=True,label="队列消费",label_xy=(865,1165))
line([(1250,1195),(1380,1195)],color="#C55A11",width=3,dashed=True,label="二次校验后执行",label_xy=(1260,1165))
line([(1730,1195),(1850,1195)],color="#5B9BD5",width=2,dashed=True,label="状态 / 结果事件",label_xy=(1735,1165))
line([(1970,1140),(2150,1100),(2150,80),(1770,80),(1770,175)],color="#5B9BD5",width=2,dashed=True,label="SSE / 持久化结果",label_xy=(1980,1030))

legend=(480,1400,1740,1580)
d.rounded_rectangle((legend[0]*S,legend[1]*S,legend[2]*S,legend[3]*S),radius=18*S,fill="white",outline="#A6A6A6",width=2*S)
legend_text="交互语义\n实线：Supervisor 路由 / 全局状态\n绿虚线：结构化 AgentResult / 协作产物\n橙虚线：调度与浏览器执行；无全量广播 / 普遍 Handoff"
centered_text((legend[0]*S,legend[1]*S,legend[2]*S,legend[3]*S),legend_text,26,max_chars=42)

img.save(OUT)
print(OUT)
