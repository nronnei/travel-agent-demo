import { createHash } from 'node:crypto';
import {
  Inject,
  Injectable,
  Logger,
  ServiceUnavailableException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import {
  RetrieveCommand,
  type BedrockAgentRuntimeClient,
  type KnowledgeBaseRetrievalResult,
} from '@aws-sdk/client-bedrock-agent-runtime';
import {
  KbSearchRequestSchema,
  type KbSearchResponse,
  type KbSearchResult,
} from '@travel-agent/shared';
import type { z } from 'zod';

export const KB_CLIENT = Symbol('KB_CLIENT');

/**
 * Guests only ever see public articles in their current version that are
 * written for guests: a public article for staff (such as advisor recruiting)
 * stays out too. The filter also keeps out files with no tags, such as the
 * eval questions that sit in the same bucket.
 */
export const GUEST_FILTER = {
  andAll: [
    { equals: { key: 'visibility', value: 'public' } },
    { equals: { key: 'status', value: 'active' } },
    {
      orAll: [
        { listContains: { key: 'audience', value: 'customer' } },
        { listContains: { key: 'audience', value: 'both' } },
      ],
    },
  ],
};

const GUEST_AUDIENCES = ['customer', 'both'];

/**
 * Searches the Bedrock Knowledge Base named by `KB_KNOWLEDGE_BASE_ID`. Logs
 * carry the query's length and a hash prefix, never the text.
 */
@Injectable()
export class KbService {
  private readonly logger = new Logger('Kb');
  private readonly knowledgeBaseId: string | undefined;

  constructor(
    config: ConfigService,
    @Inject(KB_CLIENT) private readonly client: BedrockAgentRuntimeClient,
  ) {
    this.knowledgeBaseId =
      config.get<string>('KB_KNOWLEDGE_BASE_ID') || undefined;
  }

  async search(
    request: z.output<typeof KbSearchRequestSchema>,
    caller: string,
  ): Promise<KbSearchResponse> {
    if (!this.knowledgeBaseId) {
      throw new ServiceUnavailableException(
        'The knowledge base is not configured',
      );
    }
    const started = Date.now();
    const response = await this.client.send(
      new RetrieveCommand({
        knowledgeBaseId: this.knowledgeBaseId,
        retrievalQuery: { text: request.query },
        retrievalConfiguration: {
          managedSearchConfiguration: {
            numberOfResults: request.maxResults,
            filter: GUEST_FILTER,
          },
        },
      }),
    );
    const results = (response.retrievalResults ?? [])
      .map(toResult)
      .filter((r): r is KbSearchResult => r !== undefined);
    this.logger.log(
      `kb search caller=${caller} query_len=${request.query.length} ` +
        `query_hash=${hash(request.query)} results=${results.map((r) => r.articleId).join(',')} ` +
        `ms=${Date.now() - started}`,
    );
    return { query: request.query, results };
  }
}

/** Drops anything GUEST_FILTER should have, in case the filter ever misses. */
function toResult(r: KnowledgeBaseRetrievalResult): KbSearchResult | undefined {
  const meta = (r.metadata ?? {}) as Record<string, unknown>;
  const audience = Array.isArray(meta.audience) ? meta.audience : [];
  if (
    meta.visibility !== 'public' ||
    meta.status !== 'active' ||
    !audience.some((a) => GUEST_AUDIENCES.includes(String(a)))
  )
    return undefined;
  const text = r.content?.text;
  if (typeof meta.source_id !== 'string' || !text) return undefined;
  return {
    articleId: meta.source_id,
    title: typeof meta.title === 'string' ? meta.title : meta.source_id,
    text,
    score: r.score ?? 0,
  };
}

function hash(text: string): string {
  return createHash('sha256').update(text).digest('hex').slice(0, 8);
}
