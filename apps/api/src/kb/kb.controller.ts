import {
  Body,
  Controller,
  Headers,
  HttpCode,
  Post,
  UseGuards,
} from '@nestjs/common';
import {
  KbSearchRequestSchema,
  SEARCH_CLIENT_HEADER,
  toSearchClient,
  type KbSearchResponse,
} from '@travel-agent/shared';
import { parse } from '../common/validation.js';
import { SearchTokenGuard } from '../search/search-token.guard.js';
import { KbService } from './kb.service.js';

/**
 * `POST /api/kb/search`: the Snapaway Travel knowledge base, for all three
 * backends. Uses web search's token and caller header.
 */
@Controller('kb')
@UseGuards(SearchTokenGuard)
export class KbController {
  constructor(private readonly kb: KbService) {}

  @Post('search')
  @HttpCode(200)
  search(
    @Body() body: unknown,
    @Headers(SEARCH_CLIENT_HEADER) client?: string,
  ): Promise<KbSearchResponse> {
    return this.kb.search(
      parse(KbSearchRequestSchema, body),
      toSearchClient(client, 'unknown'),
    );
  }
}
