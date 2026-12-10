import {researchRunResponse} from '../service';

export const dynamic = 'force-dynamic';
export async function GET(request: Request) {
  return researchRunResponse(request);
}
