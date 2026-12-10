import {env} from 'cloudflare:workers';
import {getChatGPTUser} from '../../chatgpt-auth';
import {workspaceResponse} from '../../../lib/workspace-proxy';

export async function researchRunResponse(request: Request) {
  const settings = env as typeof env & {RESEARCH_RUN_SITE_IDENTITY?: string};
  // Configure this only behind a verified Sites ingress that replaces all
  // caller identity headers. Local development cannot trust those headers.
  if (import.meta.env.DEV || settings.RESEARCH_RUN_SITE_IDENTITY !== 'trusted-platform') {
    return Response.json({error: '当前入口尚未接通可信的 Sites 登录。', code: 'RUN_INGRESS_UNAVAILABLE', identity: null}, {
      status: 503, headers: {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'},
    });
  }
  const user = request.headers.has('Authorization') ? null : await getChatGPTUser();
  return workspaceResponse(request, user, settings);
}
