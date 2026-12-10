import {env} from 'cloudflare:workers';
import {getChatGPTUser} from '../../chatgpt-auth';
import {factorCatalogResponse, type CatalogSettings} from '../../../lib/factor-catalog';

export const dynamic = 'force-dynamic';

export async function GET(request: Request) {
  const settings = env as CatalogSettings;
  // This flag is a deployment assertion, not a header/Host inference. Set it only
  // behind a verified Sites ingress that replaces all caller identity headers.
  // Local/dev routes never turn user headers into authenticated browser identity.
  const trustedBrowserIngress = !import.meta.env.DEV && settings.CATALOG_SITE_IDENTITY === 'trusted-platform';
  const browserUser = trustedBrowserIngress && !request.headers.has('Authorization') ? await getChatGPTUser() : null;
  return factorCatalogResponse(request, settings, {browserUser, trustedBrowserIngress});
}
