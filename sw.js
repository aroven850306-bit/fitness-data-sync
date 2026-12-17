// 꿀비스 라이브 코치 Pro v5.8 - PWABuilder & 오프라인 캐시용 서비스 워커
const CACHE_NAME = 'kkulvis-pro-v5-8';
const ASSETS_TO_CACHE = [
  './kkulvis_live_coach_pro_v2.html',
  './manifest.json'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS_TO_CACHE)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// 네트워크 우선 전략 (항상 최신 코치 앱/리포트를 불러오되 오프라인 시 캐시 사용)
self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const url = event.request.url;
  // 외부 API(Gemini, GitHub Raw, OSM 지도 타일)는 캐시하지 않고 바로 통신
  if (url.includes('googleapis.com') || url.includes('raw.githubusercontent.com') || url.includes('openstreetmap.org')) {
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        const clone = res.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone)).catch(() => {});
        return res;
      })
      .catch(() => caches.match(event.request))
  );
});
