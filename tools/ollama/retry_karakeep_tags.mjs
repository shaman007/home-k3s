// Run inside the pinned Karakeep worker image. Use its native Liteque SDK, never task SQL writes.
import {DatabaseSync} from 'node:sqlite';
import {createHash} from 'node:crypto';
import {SqliteQueue, buildDBClient} from 'liteque';

const enqueue = process.argv.includes('--enqueue');
const offset = process.argv.indexOf('--ids');
if (offset < 0) throw new Error('Provide explicit --ids');
const ids = process.argv.slice(offset + 1).filter(id => id !== '--enqueue');
if (!ids.length || new Set(ids).size !== ids.length || ids.some(id => !/^[a-z0-9]{20,30}$/.test(id))) throw new Error('Invalid ID set');
if (process.env.INFERENCE_TEXT_MODEL !== 'qwen3.5:4b' || process.env.INFERENCE_OUTPUT_SCHEMA !== 'structured' || process.env.OLLAMA_BASE_URL !== 'http://ollama.ollama.svc.cluster.local:11435') throw new Error('Reviewed inference configuration is not active');
const db = new DatabaseSync('/data/db.db', {readOnly:true});
const tasks = new DatabaseSync('/data/queue.db', {readOnly:true});
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const before = ids.map(id => {
  const row = db.prepare('SELECT id,taggingStatus,summarizationStatus,embeddingStatus,summary FROM bookmarks WHERE id=?').get(id);
  if (!row) throw new Error('Missing bookmark');
  const human = db.prepare("SELECT tagId FROM tagsOnBookmarks WHERE bookmarkId=? AND attachedBy='human' ORDER BY tagId").all(id).map(x=>x.tagId);
  return {id,state:row.taggingStatus,summary_sha256:digest(row.summary),human_tags_sha256:digest(human),human_tags:human.length,summarization:row.summarizationStatus,embedding:row.embeddingStatus};
});
if (before.some(row => !['failure','success'].includes(row.state))) throw new Error('Some targets are already pending or have unexpected state');
console.log(JSON.stringify({phase:'before',rows:before}));
if (enqueue) {
  const backend = buildDBClient('/data/queue.db', {walEnabled:true});
  const queue = new SqliteQueue('openai_queue', backend, {defaultJobArgs:{numRetries:3},keepFailedJobs:false});
  for (const row of before) {
    if (row.state === 'success') continue;
    const active = tasks.prepare("SELECT count(*) n FROM tasks WHERE queue='openai_queue' AND json_extract(payload,'$.bookmarkId')=? AND json_extract(payload,'$.type')='tag'").get(row.id).n;
    if (active) { console.log(JSON.stringify({id:row.id,already_queued:true})); continue; }
    const job = await queue.enqueue({bookmarkId:row.id,type:'tag'}, {priority:50});
    console.log(JSON.stringify({id:row.id,job_id:String(job.id),queued:true}));
  }
}
db.close(); tasks.close();
