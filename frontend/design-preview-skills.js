// 스킬북 예시 데이터 + 요청 처리 — design-preview 모드 전용.
// 모양은 백엔드(app_server.py /api/skills*, qai_store.py)에서 그대로 따왔다:
//   개인 스킬 목록  {id, name, description, folder, source_shared_id, created_at, updated_at}
//   개인 스킬 상세  + {body, source_thread_id}
//   공유 스킬       {id, name, description, author_name, author_dept, author_is_nickname,
//                    import_count, created_at, updated_at, source_skill_id, likes, liked, mine}
//   my_shares       {개인스킬id: 공유id}
// 실제 저장은 하지 않고 이 모듈 안의 배열만 고친다(새로고침하면 처음으로 돌아간다).

const iso = (daysAgo) => new Date(Date.now() - daysAgo * 86400000).toISOString();

const BODY_SAMPLE = `---
name: cpk-weekly-report
description: 주간 CPK 리포트를 만드는 순서와 표 양식.
---

## When to Use
주간 품질 회의 전에 CPK 하위 항목을 정리할 때 쓴다.

## Steps
1. 대상 라인·기간을 확인한다(기본: 최근 7일).
2. \`snowman.part_measure\` 에서 CPK 하위 10개를 뽑는다.
3. 아래 표 양식으로 정리하고, 1.33 미만은 굵게 표시한다.

| PART ID | 측정 항목 | CPK | 판정 |
|---|---|---|---|
| ... | ... | ... | ... |

## Notes
- 규격(UCL/LCL)이 바뀐 항목은 추세 비교에서 빼고 따로 적는다.
`;

// ── 공용 스킬(읽기 전용) — 실제 레포의 .hermes/skills 에서 이름·설명을 가져왔다 ──
const PUBLIC_SKILLS = [
  { name: 'qai-html-report', category: '보고', description: '메일 본문 HTML을 만들 때의 규칙과 템플릿. 메일 발송 요청 시 qai_prepare_mail 앞에서 사용한다.' },
  { name: 'qai-capabilities', category: '안내', description: 'WAVE 자체의 기능·사용법·연결된 데이터(DB/테이블/갱신주기)를 묻는 메타 질문에 답할 때 참고하는 안내.' },
  { name: 'cpk-basics', category: '품질', description: 'CPK·PPK 의 정의와 판정 기준(1.33/1.67), 자주 하는 오해를 정리했다.' },
  { name: 'ocap-guide', category: '품질', description: '알람 발생 시 OCAP 대응 절차와 보고 양식.' },
];

const PUBLIC_CATEGORIES = {
  '품질': '공정능력·알람 대응 등 품질 업무 공통 스킬',
  '보고': '메일·리포트 양식',
  '안내': 'WAVE 사용법 안내',
};

// ── 내 스킬 ──────────────────────────────────────────────────────────────────
let personal = [
  { id: 'ps-1', name: 'cpk-weekly-report', description: '주간 CPK 리포트를 만드는 순서와 표 양식.', body: BODY_SAMPLE, folder: '품질/정기보고', source_thread_id: 'mock-thread-1', source_shared_id: null, created_at: iso(21), updated_at: iso(1) },
  { id: 'ps-2', name: 'lot-trace', description: 'LOT 이력을 공정 순서대로 따라가며 이상 구간을 좁히는 절차.', body: BODY_SAMPLE, folder: '품질', source_thread_id: null, source_shared_id: 'sh-2', created_at: iso(14), updated_at: iso(3) },
  { id: 'ps-3', name: 'mrb-minutes', description: 'MRB 회의록에서 결정사항·액션아이템만 뽑아 정리한다.', body: BODY_SAMPLE, folder: '회의', source_thread_id: null, source_shared_id: null, created_at: iso(9), updated_at: iso(5) },
  { id: 'ps-4', name: 'yield-trend', description: '수율 추이를 주 단위로 비교하고 변곡점을 찾는다.', body: BODY_SAMPLE, folder: null, source_thread_id: null, source_shared_id: null, created_at: iso(6), updated_at: iso(6) },
  { id: 'ps-5', name: 'spec-change-check', description: '규격 변경 이력이 있는 항목을 걸러내 추세 비교에서 제외한다.', body: BODY_SAMPLE, folder: '품질', source_thread_id: null, source_shared_id: null, created_at: iso(2), updated_at: iso(2) },
];

let folders = ['품질', '품질/정기보고', '회의'];

// ── 공유된 스킬 ──────────────────────────────────────────────────────────────
let shared = [
  { id: 'sh-1', name: 'cpk-weekly-report', description: '주간 CPK 리포트를 만드는 순서와 표 양식.', body: BODY_SAMPLE, author_name: '이은우', author_dept: '품질팀', author_is_nickname: false, import_count: 12, likes: 8, liked: false, mine: true, source_skill_id: 'ps-1', created_at: iso(10), updated_at: iso(1) },
  { id: 'sh-2', name: 'lot-trace', description: 'LOT 이력을 공정 순서대로 따라가며 이상 구간을 좁히는 절차.', body: BODY_SAMPLE, author_name: '공정분석러', author_dept: '', author_is_nickname: true, import_count: 34, likes: 21, liked: true, mine: false, source_skill_id: null, created_at: iso(30), updated_at: iso(7) },
  { id: 'sh-3', name: 'alarm-triage', description: '알람 폭주 시 우선순위를 가르는 기준과 1차 대응.', body: BODY_SAMPLE, author_name: '김민수', author_dept: '설비기술팀', author_is_nickname: false, import_count: 7, likes: 5, liked: false, mine: false, source_skill_id: null, created_at: iso(18), updated_at: iso(4) },
  { id: 'sh-4', name: 'mail-summary', description: '분석 결과를 임원 보고용 3줄 요약으로 바꾼다.', body: BODY_SAMPLE, author_name: '박지현', author_dept: '품질기획팀', author_is_nickname: false, import_count: 52, likes: 41, liked: false, mine: false, source_skill_id: null, created_at: iso(45), updated_at: iso(12) },
];

let nickname = '';

const SORTS = {
  likes: (a, b) => b.likes - a.likes,
  recent: (a, b) => (a.updated_at < b.updated_at ? 1 : -1),
  imports: (a, b) => b.import_count - a.import_count,
};

const myShares = () => Object.fromEntries(
  shared.filter((s) => s.mine && s.source_skill_id).map((s) => [s.source_skill_id, s.id]),
);

// 목록은 본문을 싣지 않는다(백엔드와 같은 규칙) — 본문은 상세에서만 준다.
const strip = ({ body, ...rest }) => rest;   // eslint-disable-line no-unused-vars

/** 스킬북 요청이면 처리하고 true, 아니면 false(다른 처리기로 넘긴다).
 *  ⚠️ path 에는 쿼리(?sort=…)가 없다 — 쿼리는 원본 url 에서 읽는다. */
export function handleSkillRequest({ path, method, body, json, url }) {
  if (!path.startsWith('/api/skills')) return false;
  const query = new URL(url || path, 'http://localhost').searchParams;

  // ── 목록 ──
  if (path === '/api/skills' && method === 'GET') {
    json({
      public: PUBLIC_SKILLS,
      public_categories: PUBLIC_CATEGORIES,
      personal: personal.map(strip),
      my_shares: myShares(),
      personal_folders: folders,
      personal_limit: 50,
    });
    return true;
  }

  if (path === '/api/skills/shared' && method === 'GET') {
    const sort = query.get('sort') || 'likes';
    json({
      shared: [...shared].sort(SORTS[sort] || SORTS.likes).map(strip),
      my_shares: myShares(),
      my_nickname: nickname,
    });
    return true;
  }

  // ── 공용 스킬 상세 ──
  let m = path.match(/^\/api\/skills\/public\/(.+)$/);
  if (m) {
    const name = decodeURIComponent(m[1]);
    const got = PUBLIC_SKILLS.find((s) => s.name === name);
    if (!got) return json({ detail: '공용 스킬을 찾을 수 없습니다.' }, 404), true;
    json({ skill: { ...got, body: BODY_SAMPLE } });
    return true;
  }

  // ── 내 스킬 상세·수정·삭제·AI 수정·폴더 이동 ──
  m = path.match(/^\/api\/skills\/personal\/([^/]+)(\/revise|\/folder)?$/);
  if (m) {
    const skill = personal.find((s) => s.id === m[1]);
    if (!skill) return json({ detail: '스킬을 찾을 수 없습니다.' }, 404), true;
    const sub = m[2] || '';
    if (sub === '/revise') {
      skill.body = `${skill.body}\n\n<!-- 디자인 미리보기: AI 수정 결과는 흉내만 냅니다 -->\n`;
      skill.updated_at = new Date().toISOString();
      json({ skill, note: '예시 응답입니다 — 실제 AI 수정은 백엔드가 있어야 동작합니다.' });
      return true;
    }
    if (sub === '/folder') {
      skill.folder = body.folder ?? null;
      json({ skill });
      return true;
    }
    if (method === 'PUT') {
      Object.assign(skill, {
        name: body.name ?? skill.name,
        description: body.description ?? skill.description,
        body: body.body ?? skill.body,
        updated_at: new Date().toISOString(),
      });
      json({ skill });
      return true;
    }
    if (method === 'DELETE') {
      personal = personal.filter((s) => s.id !== skill.id);
      json({ ok: true });
      return true;
    }
    json({ skill });
    return true;
  }

  // ── 폴더 ──
  if (path.startsWith('/api/skills/folders')) {
    if (method === 'POST') { if (body.path && !folders.includes(body.path)) folders.push(body.path); }
    else if (method === 'PATCH') { folders = folders.map((f) => (f === body.from ? body.to : f)); }
    else if (method === 'DELETE') {
      const target = query.get('path');
      folders = folders.filter((f) => f !== target);
    }
    json({ personal_folders: folders, personal: personal.map(strip) });
    return true;
  }

  // ── 공유 ──
  m = path.match(/^\/api\/skills\/shared\/([^/]+)(\/like|\/import|\/download)?$/);
  if (m) {
    const item = shared.find((s) => s.id === m[1]);
    if (!item) return json({ detail: '공유된 스킬을 찾을 수 없습니다.' }, 404), true;
    const sub = m[2] || '';
    if (sub === '/like') {
      item.liked = !item.liked;
      item.likes += item.liked ? 1 : -1;
      json({ skill: item });
      return true;
    }
    if (sub === '/import') {
      const copy = { ...item, id: `ps-${Date.now()}`, folder: null, source_shared_id: item.id, source_thread_id: null, created_at: new Date().toISOString(), updated_at: new Date().toISOString() };
      personal.unshift(copy);
      item.import_count += 1;
      json({ skill_id: copy.id, skill: copy });
      return true;
    }
    if (sub === '/download') return json({ detail: '디자인 미리보기에서는 내려받기를 지원하지 않습니다.' }, 404), true;
    if (method === 'PUT') {           // 공유본 최신화
      const src = personal.find((s) => s.id === item.source_skill_id);
      if (src) Object.assign(item, { name: src.name, description: src.description, body: src.body });
      item.updated_at = new Date().toISOString();
      json({ skill: item });
      return true;
    }
    if (method === 'DELETE') {        // 공유 취소
      shared = shared.filter((s) => s.id !== item.id);
      json({ ok: true });
      return true;
    }
    json({ skill: item });
    return true;
  }

  if (path === '/api/skills/shared' && method === 'POST') {
    const src = personal.find((s) => s.id === body.skill_id);
    const item = {
      id: `sh-${Date.now()}`,
      name: src?.name || body.name || '이름 없음',
      description: src?.description || '',
      body: src?.body || BODY_SAMPLE,
      author_name: nickname || '이은우',
      author_dept: nickname ? '' : '품질팀',
      author_is_nickname: Boolean(nickname),
      import_count: 0, likes: 0, liked: false, mine: true,
      source_skill_id: body.skill_id || null,
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    };
    shared.unshift(item);
    json({ skill: item, shared_id: item.id });
    return true;
  }

  if (path === '/api/skills/nickname' && method === 'PUT') {
    nickname = String(body.nickname || '');
    json({ my_nickname: nickname });
    return true;
  }

  // 초안(대화에서 만든 스킬 후보) — 미리보기에서는 쓰지 않는다.
  if (path.startsWith('/api/skills/drafts')) {
    json({ detail: '디자인 미리보기에서 지원하지 않는 요청입니다.' }, 404);
    return true;
  }

  json({ detail: '디자인 미리보기에서 지원하지 않는 요청입니다.' }, 404);
  return true;
}
