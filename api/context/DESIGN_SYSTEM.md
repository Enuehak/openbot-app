# 승범님 제품 디자인 시스템 (요약·실행용)

## 1. 정체성
- 다크 글래스 + 웹GL2 쉐이더 안개 배경. 마인크래프트 블러 셰이더 감성(부드러운 굴절·안개 흐름).
- 참조 톤: Manus 70% / Poe 25~30% (여백·계층은 Manus, 모델 선택 UI는 Poe).
- 첫 화면에서 "AI가 일을 하고 있다"는 느낌이 나야 한다(진행 카드·스트리밍 텍스트·상태 배지).

## 2. 토큰 (CSS 변수, 새 값을 만들지 말고 이걸 우선 사용)
```css
:root{
  --bg-0:#05070d; --bg-1:#0a0f18;
  --surface: rgba(18,23,34,.55);
  --surface-strong: rgba(12,16,25,.82);
  --stroke: rgba(255,255,255,.10);
  --stroke-strong: rgba(255,255,255,.18);
  --text-1:#f2f5fa; --text-2:#b7c1d4; --text-3:#7c879b;
  --accent-1:#7c9cff; --accent-2:#b98cff; --accent-3:#4fd1c5;
  --ok:#3ddc97; --warn:#ffb020; --err:#ff6b6b;
  --r-sm:10px; --r-md:16px; --r-lg:22px; --r-full:999px;
  --blur-card:blur(24px) saturate(140%);
  --shadow-1:0 1px 0 rgba(255,255,255,.06) inset, 0 8px 24px rgba(0,0,0,.35);
  --shadow-2:0 24px 60px rgba(0,0,0,.45);
  --font:"Pretendard Variable",Pretendard,-apple-system,"Apple SD Gothic Neo",system-ui,sans-serif;
}
```

## 3. 레이아웃 기준
| 뷰포트 | 규칙 |
|---|---|
| 393×852 (iPhone 14 Pro) | 좌우 패딩 16px, 하단 safe-area + 88px, 카드 간격 12px, 입력창 하단 고정 |
| 1440×900 | 좌 사이드바 272px / 본문 최대 920px / 우 패널 옵션 |
- 가로 스크롤 절대 금지(`overflow-x:hidden` + `min-width:0` 습관).
- 터치 타깃 최소 44×44px.

## 4. 성능
- 내부 렌더 해상도 0.5~0.75x 후 CSS 업스케일(쉐이더 캔버스).
- `filter: blur()` 남용 금지 — 큰 영역은 미리 흐린 텍스처 사용.
- 60fps 목표. 프레임 드랍 5% 초과 시 애니메이션 단순화.
- `prefers-reduced-motion: reduce` → 모든 배경 애니메이션 정지.

## 5. 접근성
- 본문 대비 4.5:1 이상, 큰 텍스트 3:1 이상.
- 포커스 링: `outline:2px solid var(--accent-1); outline-offset:2px`.
- 모든 아이콘 버튼에 `aria-label`.

## 6. 금지 목록 (자동 실패 처리)
- 정지 이미지 줌인/줌아웃(Ken Burns), PPT식 슬라이드 전환, 크로스페이드로 길이 늘리기.
- 테스트용 잔여 파일(`test.html`, `*-test.css`) 배포본 포함.
- 하드코딩된 API 키·비밀번호.
- 라이트 테마 강제(다크가 기본, 라이트는 옵션).

## 7. openbot.ink 실제 토큰 (2026-12-03 라이브 styles.css 기준 — 이 사이트를 고칠 땐 이 값이 우선)
```css
:root{
  --bg:#06070b; --ink:#f4f2ee; --ink-2:#d6d3d9; --ink-soft:#b6b3be; --muted:#8d8a97; --faint:#66646f;
  --line:rgba(255,255,255,.09); --line-2:rgba(255,255,255,.055);
  --glass:rgba(15,16,22,.58); --glass-2:rgba(21,22,29,.72); --glass-3:rgba(28,29,37,.86);
  --amber:#f2bd8c; --amber-2:#e59a7f; --rose:#e28f8b; --blue:#9db9f5;
  --ok:#57d8a4; --warn:#f2c469; --bad:#f0796f;
  --r-xl:26px; --r-lg:20px; --r-md:14px; --r-sm:10px;
  --ease:cubic-bezier(.16,1,.3,1); --sb:272px;
  --font:"Pretendard Variable","Pretendard",-apple-system,system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
}
```
- 새 변수를 만들지 말고 위 토큰을 쓴다. 표면은 `linear-gradient(180deg,rgba(30,31,39,.72),rgba(19,20,26,.70))` +
  `1px` 반투명 테두리 + `blur(30px) saturate(1.3)` 조합이 이 사이트의 '유리' 결이다.
- 사이드바 폭 272px(980px 이하에서 오버레이), 채팅 본문 최대 700px.
