import { Logger } from '@nestjs/common';
import {
  FastifyAdapter,
  type NestFastifyApplication,
} from '@nestjs/platform-fastify';
import { ConfigModule } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import type { RetrieveCommand } from '@aws-sdk/client-bedrock-agent-runtime';
import { KbSearchResponseSchema } from '@travel-agent/shared';
import { configureApp } from '../app.setup.js';
import { KbModule } from './kb.module.js';
import { GUEST_FILTER, KB_CLIENT } from './kb.service.js';

const TOKEN = 'search-token';

function hit(
  sourceId: string,
  visibility: string,
  status: string,
  audience = ['customer'],
) {
  return {
    content: { text: `${sourceId} text` },
    score: 0.5,
    metadata: {
      source_id: sourceId,
      title: `${sourceId} title`,
      visibility,
      status,
      audience,
    },
  };
}

async function app(
  env: Record<string, string>,
  send: (cmd: RetrieveCommand) => unknown,
) {
  const moduleRef = await Test.createTestingModule({
    imports: [
      ConfigModule.forRoot({
        isGlobal: true,
        ignoreEnvFile: true,
        ignoreEnvVars: true,
        load: [() => env],
      }),
      KbModule,
    ],
  })
    .overrideProvider(KB_CLIENT)
    .useValue({ send: (cmd: RetrieveCommand) => Promise.resolve(send(cmd)) })
    .compile();
  const a = moduleRef.createNestApplication<NestFastifyApplication>(
    new FastifyAdapter(),
  );
  configureApp(a);
  await a.init();
  await a.getHttpAdapter().getInstance().ready();
  return a;
}

const ENV = { SEARCH_API_TOKEN: TOKEN, KB_KNOWLEDGE_BASE_ID: 'KB123' };

describe('POST /api/kb/search', () => {
  let a: NestFastifyApplication | undefined;
  beforeEach(() => {
    vi.spyOn(Logger.prototype, 'log').mockImplementation(() => undefined);
    vi.spyOn(Logger.prototype, 'warn').mockImplementation(() => undefined);
  });
  afterEach(async () => {
    await a?.close();
    a = undefined;
    vi.restoreAllMocks();
  });

  it('asks Bedrock for public, active articles and returns only those', async () => {
    const commands: RetrieveCommand[] = [];
    a = await app(ENV, (cmd) => {
      commands.push(cmd);
      return {
        retrievalResults: [
          hit('A06', 'public', 'active'),
          hit('A10', 'public', 'deprecated'),
          hit('A28', 'internal', 'active'),
          hit('A37', 'public', 'active', ['staff']),
          hit('A40', 'public', 'active', ['both']),
          { content: { text: 'questions' }, score: 0.9, metadata: {} },
        ],
      };
    });
    const res = await a.inject({
      method: 'POST',
      url: '/api/kb/search',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'x-search-client': 'parlant',
      },
      payload: { query: 'planning fee', maxResults: 3 },
    });
    expect(res.statusCode).toBe(200);
    const body = KbSearchResponseSchema.parse(res.json());
    expect(body.results.map((r) => r.articleId)).toEqual(['A06', 'A40']);
    expect(body.results[0]).toMatchObject({
      title: 'A06 title',
      text: 'A06 text',
    });
    expect(commands[0].input).toMatchObject({
      knowledgeBaseId: 'KB123',
      retrievalQuery: { text: 'planning fee' },
      retrievalConfiguration: {
        managedSearchConfiguration: {
          numberOfResults: 3,
          filter: GUEST_FILTER,
        },
      },
    });
  });

  it('needs the search token', async () => {
    a = await app(ENV, () => ({ retrievalResults: [] }));
    const res = await a.inject({
      method: 'POST',
      url: '/api/kb/search',
      payload: { query: 'planning fee' },
    });
    expect(res.statusCode).toBe(401);
  });

  it('is unavailable without a knowledge base id', async () => {
    a = await app({ SEARCH_API_TOKEN: TOKEN }, () => ({
      retrievalResults: [],
    }));
    const res = await a.inject({
      method: 'POST',
      url: '/api/kb/search',
      headers: { authorization: `Bearer ${TOKEN}` },
      payload: { query: 'planning fee' },
    });
    expect(res.statusCode).toBe(503);
  });
});
