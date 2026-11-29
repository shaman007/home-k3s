// Use the actual pinned image's inference client, streaming SDK and Zod parser.
import fs from 'node:fs';
import {pathToFileURL} from 'node:url';
import {z} from 'zod';

const directory = '/app/apps/workers/dist';
const file = fs.readdirSync(directory).find(f => /^inference-.*\.js$/.test(f));
if (!file) throw new Error('Review changed Karakeep inference module');
const {n: InferenceClientFactory, t: EmbeddingClientFactory} = await import(pathToFileURL(`${directory}/${file}`));
const client = InferenceClientFactory.build();
if (!client || client.config.textModel !== 'qwen3.5:4b' || client.config.outputSchema !== 'structured') throw new Error('Wrong canary configuration');
const schema = z.object({title: z.string(), tags: z.array(z.string())});
const text = await client.inferFromText('Return JSON with title and tags. Bookmark: PostgreSQL backup restoration must be tested in a separate database; never overwrite production. Use exactly the tags postgresql, backups, recovery.', {schema});
const parsed = schema.parse(JSON.parse(text.response));
if (JSON.stringify([...parsed.tags].sort()) !== JSON.stringify(['backups','postgresql','recovery'])) throw new Error('Incorrect tags');
const imageSchema = z.object({red_boxes:z.number().int(), blue_circles:z.number().int(), zone:z.string()});
const image = await client.inferFromImage('Count the visible shapes and read the zone. Return only JSON with red_boxes, blue_circles and zone.', 'image/png', process.env.CANARY_IMAGE, {schema:imageSchema});
const visible = imageSchema.parse(JSON.parse(image.response));
if (visible.red_boxes !== 4 || visible.blue_circles !== 3 || !visible.zone.includes('B-42')) throw new Error('Incorrect image contents');
const summary = await client.inferFromText('Summarize in one sentence: a PostgreSQL backup was restored into an isolated test database and row counts matched; production was untouched.');
if (!summary.response.trim() || /<\/?think>/.test(summary.response)) throw new Error('Invalid plain summary');
const embedded = await EmbeddingClientFactory.build().generateEmbeddingFromText(['synthetic canary only']);
if (embedded.embeddings[0].length !== 768) throw new Error('Embedding dimension changed');
console.log(JSON.stringify({canary:'karakeep',ok:true,structured:parsed,image:visible,summary:summary.response,embedding_dimensions:768,context:client.config.contextLength}));
