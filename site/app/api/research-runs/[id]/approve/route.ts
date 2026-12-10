import {researchRunResponse} from '../../service';

export const dynamic = 'force-dynamic';
export async function POST(request: Request) {
  return researchRunResponse(request);
}
