// 답변 마크다운 → HTML 을 화면에 넣기 전에 거른다(XSS).
// 답에는 사이트 화면 글자(위젯 화면 동기화)·DB 값·문서 글자가 섞여 들어오고, 모델이 그 안의
// "이 HTML 을 그대로 출력하라" 같은 문장을 따를 수 있다. marked 는 HTML 을 거르지 않으므로
//   · 스크립트·이벤트 속성(onerror 등)·iframe·form 은 지우고
//   · 링크는 http/https/mailto·같은 사이트 주소만 남기고(javascript: 등은 지움)
//   · 그림은 WAVE 자기 주소(상대 경로)·data:image 만 — 바깥 주소 그림은 대화 내용을 주소에 실어
//     밖으로 보내는 통로가 될 수 있어 지운다.
import DOMPurify from "dompurify";

const SAFE_URI = /^(?:(?:https?|mailto):|[^a-z]|[a-z+.-]+(?:[^a-z+.\-:]|$))/i;

function sameOriginImage(src) {
  if (/^data:image\//i.test(src)) return true;
  try { return new URL(src, window.location.href).origin === window.location.origin; } catch { return false; }
}

let hooked = false;
function hook() {
  if (hooked) return;
  hooked = true;
  DOMPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node.tagName === "IMG" && !sameOriginImage(node.getAttribute("src") || "")) node.removeAttribute("src");
    // 새 창 링크는 opener 를 끊는다(열린 쪽이 WAVE 창을 바꾸지 못하게)
    if (node.tagName === "A" && node.getAttribute("target")) node.setAttribute("rel", "noopener noreferrer");
  });
}

export function safeHtml(html) {
  hook();
  return DOMPurify.sanitize(html, {
    ALLOWED_URI_REGEXP: SAFE_URI,
    FORBID_TAGS: ["style", "form", "input", "button", "textarea", "select", "iframe", "object", "embed"],
    ADD_DATA_URI_TAGS: ["img"],
  });
}
