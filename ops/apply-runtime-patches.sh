# openbot.ink 런타임 안정화 패치 (2026-12-02 🛡️ 부대가 클러스터에 적용한 값)
# 새로 배포/재생성할 때 같은 값을 다시 적용한다.
#
#   oc apply -f ops/video-counter-rbac.yaml      # 영상 카운터 전용 SA + Role
#   bash ops/apply-runtime-patches.sh            # 아래 패치들
#
# 1) 메모리: 구 openbot-connect 가 limits.memory 14Gi 로 샌드박스 30Gi 쿼터를 잡아먹고 있었다.
# 2) 무중단 롤아웃: replicas 1 에 maxUnavailable 25% 면 교체 중 503 이 났다 → maxUnavailable 0 + readiness.
# 3) revisionHistoryLimit: 롤아웃마다 ReplicaSet 이 쌓여 쿼터(30)가 차면 새 배포가 아예 안 된다.

set -e
NS=${NS:-enuehak-dev}

oc -n "$NS" patch deploy/openbot-connect --type=strategic -p \
  '{"spec":{"revisionHistoryLimit":2,"template":{"spec":{"containers":[{"name":"openbot-connect","resources":{"limits":{"memory":"4Gi"},"requests":{"memory":"1Gi"}}}]}}}}'

oc -n "$NS" patch deploy/openbot-conn-2 --type=strategic -p \
  '{"spec":{"revisionHistoryLimit":2,"strategy":{"type":"RollingUpdate","rollingUpdate":{"maxUnavailable":0,"maxSurge":1}},"template":{"spec":{"serviceAccountName":"openbot-api","containers":[{"name":"openbot-conn-2","resources":{"limits":{"memory":"3Gi"},"requests":{"memory":"512Mi"}},"startupProbe":{"httpGet":{"path":"/api/health","port":8080},"periodSeconds":5,"failureThreshold":30},"readinessProbe":{"httpGet":{"path":"/api/health","port":8080},"initialDelaySeconds":3,"periodSeconds":10,"timeoutSeconds":3,"failureThreshold":3}}]}}}}'

oc -n "$NS" patch deploy/openbot-web2 --type=strategic -p \
  '{"spec":{"revisionHistoryLimit":2,"strategy":{"type":"RollingUpdate","rollingUpdate":{"maxUnavailable":0,"maxSurge":1}},"template":{"spec":{"containers":[{"name":"openbot-web2","startupProbe":{"httpGet":{"path":"/","port":8080},"periodSeconds":5,"failureThreshold":30},"readinessProbe":{"httpGet":{"path":"/","port":8080},"initialDelaySeconds":3,"periodSeconds":10,"timeoutSeconds":3,"failureThreshold":3}}]}}}}'

# 쿼터가 찬 상태에서 죽은 ReplicaSet 정리 (0/0)
oc -n "$NS" get rs --no-headers | awk '$2=="0"&&$3=="0"{print $1}' | xargs -r oc -n "$NS" delete rs --wait=false

# 4) 디자인·코딩 봇(/api/jake/chat): 클러스터 내부 무료 API 풀 라우터(pool-router)로 연결.
#    라우터 키는 Secret pool-router-auth 에서만 주입한다(프런트엔드·저장소에 값 없음).
oc -n "$NS" set env deploy/openbot-conn-2 --from=secret/pool-router-auth \
  ROUTER_URL=http://pool-router:8080 >/dev/null
