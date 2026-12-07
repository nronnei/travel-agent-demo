import { z } from 'zod';

/**
 * Knowledge-base search over the Snapaway Travel articles, served by the Nest
 * API (`POST /api/kb/search`) from a Bedrock Knowledge Base. The API returns
 * only public, active articles, whatever the caller asks for. Parlant mirrors
 * the response in `apps/parlant/travel_agent/kb_client.py`.
 */

export const KbSearchRequestSchema = z.object({
  query: z.string().trim().min(2).max(1000),
  maxResults: z.number().int().min(1).max(8).default(5),
});

export const KbSearchResultSchema = z.object({
  /** The article id, e.g. "A06". */
  articleId: z.string(),
  title: z.string(),
  /** The matching passage, not the whole article. */
  text: z.string(),
  score: z.number(),
});

export const KbSearchResponseSchema = z.object({
  query: z.string(),
  results: z.array(KbSearchResultSchema),
});

export type KbSearchRequest = z.input<typeof KbSearchRequestSchema>;
export type KbSearchResult = z.infer<typeof KbSearchResultSchema>;
export type KbSearchResponse = z.infer<typeof KbSearchResponseSchema>;
