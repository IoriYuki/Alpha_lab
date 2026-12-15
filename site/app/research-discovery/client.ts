import {isRecord, userIdPattern} from '../../lib/workspace-contract';

export async function request(path: string, body?: Record<string, unknown>) {
  const response = await fetch(path, {method: body ? 'POST' : 'GET', cache: 'no-store', redirect: 'error',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  if (response.status === 401) throw Error('请先使用 ChatGPT 登录，再读取或运行。');
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok || !isRecord(data)) throw Error(isRecord(data) && typeof data.error === 'string' ? data.error : '服务暂不可用，请稍后重试。');
  if (!isRecord(data.identity) || typeof data.identity.user_id !== 'string' || !userIdPattern.test(data.identity.user_id)) throw Error('无法核对当前用户。');
  return {data, owner: data.identity.user_id};
}
export const message = (e: unknown) => e instanceof Error ? e.message : '请求未完成，请重试。';
