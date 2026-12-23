// WAVE 캐릭터: 로고와 같은 둥근 네모 칸으로 그린 고래. 상태에 따라 눈·입·지느러미·물줄기만 바뀐다.
const COLORS={d:'#1e40af',b:'#2f6bea',l:'#dbeafe',k:'#0f172a',w:'#ffffff',s:'#60a5fa',a:'#d97706',c:'#f9a8b8'};
// 파란 바탕(머리줄)용: 고래만 한 톤 밝게
const ON_BLUE={...COLORS,d:'#bfdbfe',b:'#7fb2fb',l:'#ffffff',s:'#dbeafe',a:'#fbbf24'};
const BODY=[
'......dddddd......dd..dd',
'....dddddddddd....dddddd',
'...dbbbbbbbbbbd....dddd.',
'..dbbbbbbbbbbbbd....dd..',
'.dbbbbbbbbbbbbbbd...bb..',
'.bbbbbbbbbbbbbbbbb.bbb..',
'.bbbbbbbbbbbbbbbbbbbbb..',
'.bbbbbbbbbbbbbbbbbbbbb..',
'.bbbbbbbbbbbbbbbbbbbbb..',
'.bbbbbbbbbbbbbbbbbbbb...',
'.lllllllllllbbbbbbbbb...',
'..lllllllllllbbbbbbb....',
'...lllllllllllbbbbb.....',
'.....llllllllllbb.......'];
const stamp=(ox,oy,rows)=>rows.flatMap((r,y)=>[...r].map((c,x)=>[ox+x,oy+y,c]).filter(c=>c[2]!=='.'));
const both=(y,rows,x=3)=>[...stamp(x,y,rows),...stamp(14-x-rows[0].length,y,rows)];
const FIN=stamp(13,9,['dddd','.dddd','..ddd','...d.']), FIN_UP=stamp(13,4,['...dd','..ddd','.dddd','dddd.','ddd..']);
const SMILE=stamp(5,9,['k..k','.kk.']), OPEN=stamp(5,9,['kkkk','.cc.']), FLAT=stamp(6,10,['kk']), O=stamp(6,9,['kk','kk']);
const CHEEK=[...stamp(1,9,['cc']),...stamp(11,9,['cc'])];
const EYES=['kk','kk','kk'];
// 눈 속 흰 점은 칸 안에 작게 얹는다: [x,y]
const G=(y,dx=1.2,x=3)=>[[x+dx,y+.22],[x+6+dx,y+.22]];
const POSES={
 idle:{label:'기본',use:'평소 모습',glint:G(6),face:[...both(6,EYES),...SMILE,...CHEEK,...FIN],spout:stamp(5,-5,['.s..s.','s.ss.s','..ss..','..ss..'])},
 hello:{label:'인사',use:'첫 화면',glint:G(6),face:[...both(6,EYES),...OPEN,...CHEEK,...FIN_UP],spout:stamp(4,-6,['.ss..ss.','s..ss..s','...ss...','...ss...','...ss...'])},
 think:{label:'찾는 중',use:'답을 기다릴 때',glint:G(5),face:[...both(5,EYES),...FLAT,...FIN],spout:stamp(4,-4,['ss.ss.ss','ss.ss.ss'])},
 found:{label:'찾았어요',use:'답이 나왔을 때',face:[...both(6,['.k.','k.k'],2),...OPEN,...CHEEK,...FIN_UP]},
 ask:{label:'되묻기',use:'조건을 더 물을 때',glint:G(6),face:[...both(6,EYES),...O,...FIN],spout:stamp(5,-8,['.ssss.','ss..ss','...ss.','..ss..','......','..ss..'])},
 sleep:{label:'쉬는 중',use:'로그인 전',face:[...both(8,['kkk'],2),...FIN],spout:stamp(7,-8,['.....ssss','.......s.','......s..','ssss.ssss','..s......','.s.......','ssss.....'])}
};
// 실제 로고 막대(3,5,6,4,2,3,5)를 그대로 쓴 작은 물줄기 = 답
POSES.found.spout=[3,5,6,4,2,3,5].flatMap((h,i)=>Array.from({length:h},(_,j)=>[4+i,-2-j,j===h-1?'a':'s']));
// solid: 40px 이하로 쓸 때 칸 사이 틈을 없앤다
function whale(name,attrs='',{spout=true,onBlue=false,solid=false,back=false}={}){
  const P=POSES[name],pal=onBlue?ON_BLUE:COLORS,g=new Map(),z=solid?1.03:.9,p=solid?0:.05;
  const cell=([x,y,c])=>`<rect x="${(x+p).toFixed(2)}" y="${(y+p).toFixed(2)}" width="${z}" height="${z}" rx="${solid?0:.22}" fill="${pal[c]}"/>`;
  stamp(0,0,BODY).concat(P.face).forEach(c=>g.set(c[0]+','+c[1],c));
  const cols=Array.from({length:24},()=>[]);
  for(const c of g.values())cols[c[0]].push(cell(c));
  const glint=(P.glint||[]).map(([x,y])=>`<rect x="${x}" y="${y}" width=".58" height=".58" rx=".16" fill="#fff"/>`).join('');
  const top=spout?8:0;
  // 세로줄마다 <g> 로 묶어 로고 막대처럼 줄 단위로 물결치게 한다
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 ${-top} 24 ${14+top}" ${attrs}>`+
   (spout?`<g class="spout">${P.spout.map(cell).join('')}</g>`:'')+
   (back?`<g class="back">${[...g.values()].map(([x,y])=>`<rect x="${x}" y="${y}" width="1.02" height="1.02"/>`).join('')}</g>`:'')+
   cols.map((c,i)=>`<g class="col" style="--i:${i}">${c.join('')}</g>`).join('')+`<g class="glint">${glint}</g></svg>`;
}
// 지금 쓰는 로고(WaveMark stack)
const HEIGHTS=[3,5,6,4,2,3,5];
function mark({fg='#1e40af',dim=.55,attrs=''}={}){
  let s='';
  HEIGHTS.forEach((h,x)=>{for(let j=0;j<h;j++){
    s+=`<rect x="${1.8+x*3}" y="${19.5-j*3}" width="2.4" height="2.4" rx=".55" fill="${fg}" opacity="${j===h-1?1:dim}"/>`}});
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" ${attrs}>${s}</svg>`;
}
if(typeof module!=='undefined')module.exports={whale,mark,POSES};
