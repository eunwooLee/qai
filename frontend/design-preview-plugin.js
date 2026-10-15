import { MOCK_ACTIVE_THREAD } from './src/design-preview-data.js';
import { handleSkillRequest } from './design-preview-skills.js';

// Only installed by Vite's explicit design-preview mode. All API requests stay
// inside this in-memory demo; unsupported routes never reach the real backend.
export default function designPreviewPlugin() {
  const example = structuredClone(MOCK_ACTIVE_THREAD);
  example.messages[1].payload.status.detail = '예시 데이터에서 CPK 하위 5개 항목을 확인했습니다.';
  example.messages[1].payload.insights = [
    '**예시 데이터 요약** · Thickness 항목의 CPK는 0.87로, 표시된 항목 중 가장 낮습니다.',
    '이 화면의 수치와 LOT 정보는 디자인 검토용입니다. 실제 품질 판단에는 조회 조건과 규격 기준을 확인해야 합니다.',
  ];
  const mail = {
    pending_id: 'preview-mail', sender: 'quality.demo@example.com',
    to: ['quality.demo@example.com'], subject: '[예시] SNOWMAN 공정능력 검토 결과',
    bytes: 1024, attachments: [{ filename: '공정능력_검토_예시.xlsx', tables: 1, rows: 5 }],
    body_html: '<!doctype html><html lang="ko"><meta charset="utf-8"><body style="font-family:Arial,Malgun Gothic,sans-serif;color:#344359;padding:24px;font-size:13px;line-height:1.9"><p style="font-size:11px;color:#667386">WAVE · 디자인 검토용 예시</p><h2 style="font-size:20px;color:#243651">SNOWMAN 공정능력 검토</h2><p>CPK 하위 5개 항목의 예시 결과를 공유합니다.</p><p><strong>주요 확인 항목</strong><br>Thickness · CPK 0.87<br>Width · CPK 1.02</p><p>세부 결과는 첨부된 예시 표에서 확인할 수 있습니다.</p><p style="font-size:11px;color:#667386">실제 품질 데이터 및 발송 메일이 아닙니다.</p></body></html>',
  };
  const mailThread = {
    id: 'preview-mail', title: '공정능력 분석 결과 메일 공유', updated_at: new Date().toISOString(),
    messages: [
      { id: 'mail-user', role: 'user', content: '분석 결과를 요약해서 나에게 메일로 보내줘.' },
      { id: 'mail-answer', role: 'assistant', payload: {
        status: { label: 'WAVE · 응답', detail: '제목과 본문, 첨부파일을 확인해 주세요.' },
        artifacts: [{ id: 'mail-demo', mail }],
      } },
    ],
  };
  let threads = [example, mailThread];
  const user = { username: '품질팀', loginid: 'quality.demo', deptname: '분석 워크스페이스' };
  const list = () => threads.map(t => ({ ...t, updated_at: t.updated_at || new Date().toISOString(), last_preview: '디자인 검토용 예시' }));
  return {
    name: 'qai-isolated-design-preview',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const path = new URL(req.url, 'http://localhost').pathname;
        if (!path.startsWith('/api/') && path !== '/health' && !path.startsWith('/mcp')) return next();
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        const json = (data, code = 200) => { res.statusCode = code; res.end(JSON.stringify(data)); };
        try {
          let raw = '';
          for await (const chunk of req) raw += chunk;
          const body = raw ? JSON.parse(raw) : {};
          // 스킬북(/api/skills*)은 가짓수가 많아 따로 뺐다 — design-preview-skills.js
          if (handleSkillRequest({ path, method: req.method, body, json, url: req.url })) return;
          if (path === '/api/config') return json({ sso_login_url: '' });
          if (path === '/api/sso/callback') return json({ token: 'design-preview-only', user, threads: list() });
          if (path === '/api/me') return json({ user, threads: list() });
          if (path === '/api/logout') return json({ ok: true });
          if (path === '/api/threads' && req.method === 'POST') {
            const thread = { id: `preview-${Date.now()}`, title: '새 분석', messages: [], updated_at: new Date().toISOString() };
            threads.unshift(thread);
            return json({ thread, threads: list() });
          }
          if (path === '/api/threads') return json({ threads: list() });
          if (path === '/api/mail/preview-mail/send') return json({ mail_id: '', sender: mail.sender, simulated: true });
          const match = path.match(/^\/api\/threads\/([^/]+)(.*)$/);
          if (match) {
            const thread = threads.find(t => t.id === match[1]);
            if (!thread) return json({ detail: '예시 대화를 찾을 수 없습니다.' }, 404);
            if (match[2] === '/messages/streaming') return json({ streaming: false });
            if (match[2] === '/messages/stream') {
              const response = structuredClone(/메일/.test(body.content) ? mailThread.messages[1] : example.messages[1]);
              response.id = `answer-${Date.now()}`;
              thread.messages.push({ id: `question-${Date.now()}`, role: 'user', content: body.content }, response);
              if (thread.title === '새 분석') thread.title = body.content.slice(0, 35);
              res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
              return res.end(`data: ${JSON.stringify({ event: 'done', thread, threads: list() })}\n\n`);
            }
            if (req.method === 'PATCH') {
              if (typeof body.title === 'string') thread.title = body.title;
              if (typeof body.favorite === 'boolean') thread.favorite = body.favorite;
            }
            if (req.method === 'DELETE' && !match[2]) {
              threads = threads.filter(t => t.id !== thread.id);
              return json({ thread: { id: null, title: '새 분석', messages: [] }, threads: list() });
            }
            if (match[2].startsWith('/messages/') && req.method === 'DELETE') {
              const i = thread.messages.findIndex(m => m.id === match[2].split('/').pop());
              if (i >= 0) thread.messages.splice(i, 2);
            }
            return json({ thread, threads: list() });
          }
          if (path.includes('/feedback')) return json({ ok: true });
          return json({ detail: '디자인 미리보기에서 지원하지 않는 요청입니다.' }, 404);
        } catch {
          return json({ detail: '예시 요청을 처리할 수 없습니다.' }, 400);
        }
      });
    },
  };
}
