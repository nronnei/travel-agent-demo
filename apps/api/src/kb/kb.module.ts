import { Module } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { BedrockAgentRuntimeClient } from '@aws-sdk/client-bedrock-agent-runtime';
import { SearchTokenGuard } from '../search/search-token.guard.js';
import { KbController } from './kb.controller.js';
import { KB_CLIENT, KbService } from './kb.service.js';

/** Credentials come from the standard AWS chain; the region from `AWS_REGION`. */
@Module({
  controllers: [KbController],
  providers: [
    {
      provide: KB_CLIENT,
      useFactory: (config: ConfigService) =>
        new BedrockAgentRuntimeClient({
          region: config.get<string>('AWS_REGION') || 'us-west-2',
        }),
      inject: [ConfigService],
    },
    KbService,
    SearchTokenGuard,
  ],
})
export class KbModule {}
