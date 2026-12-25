// Gateway: receives one already-batched monitoring period, submits ONE ProcessBatch
// transaction per period (strictly one at a time), and records client-side timings.
//
// Env: OUT_DIR (run directory), PORT (default 8080), FABRIC_SAMPLES, CHAINCODE (default "sensor"),
//      DROP_STALE=0 (strict FIFO instead of newest-wins), PIPELINE=1 (do not wait for commits; conflicts expected)
import express from 'express';
import * as grpc from '@grpc/grpc-js';
import { connect, signers } from '@hyperledger/fabric-gateway';
import { readFile, readdir, mkdir, appendFile, writeFile, access } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createPrivateKey } from 'node:crypto';

const here = dirname(fileURLToPath(import.meta.url));
const samples = process.env.FABRIC_SAMPLES || resolve(here, '..', '..');
const outDir = resolve(process.env.OUT_DIR || resolve(here, '..', 'runs', 'default'));
const port = Number(process.env.PORT || 8080);
const chaincodeName = process.env.CHAINCODE || 'sensor';

const METRICS = `${outDir}/metrics.csv`;
const RESULTS = `${outDir}/batch_results.jsonl`;
const HEADER = ['period', 'count', 'received_ms', 'endorse_start_ms', 'endorsed_ms', 'committed_ms',
  'endorsement_ms', 'ordering_commit_ms', 'tx_id', 'valid', 'status_code', 'block_number', 'error',
  'submit_ms', 'status_ms'];     // submit_ms: tx.submit() (to the orderer); status_ms: wait for the commit status

// Fabric TxValidationCode names (subset; unknown codes are printed as numbers).
const CODES = { 0: 'VALID', 9: 'DUPLICATE_TXID', 10: 'ENDORSEMENT_POLICY_FAILURE', 11: 'MVCC_READ_CONFLICT',
  12: 'PHANTOM_READ_CONFLICT', 254: 'NOT_VALIDATED', 255: 'INVALID_OTHER_REASON' };
const clean = (s) => String(s ?? '').replace(/[,"\r\n]/g, ' ');
const decode = (bytes) => new TextDecoder().decode(bytes);

await mkdir(outDir, { recursive: true });
try { await access(METRICS); console.error(`${METRICS} already exists. Use a new OUT_DIR for each run.`); process.exit(1); } catch { /* ok */ }
await writeFile(METRICS, HEADER.join(',') + '\n');

// ---- one persistent connection for the whole run ----
const org = `${samples}/test-network/organizations/peerOrganizations/org1.example.com`;
const first = async (d) => readFile(`${d}/${(await readdir(d))[0]}`);
const cert = await first(`${org}/users/User1@org1.example.com/msp/signcerts`);
const key = await first(`${org}/users/User1@org1.example.com/msp/keystore`);
const tls = await readFile(`${org}/peers/peer0.org1.example.com/tls/ca.crt`);
const client = new grpc.Client('localhost:7051', grpc.credentials.createSsl(tls),
  { 'grpc.ssl_target_name_override': 'peer0.org1.example.com' });
const deadline = (ms) => () => ({ deadline: Date.now() + ms });
const gateway = connect({
  client,
  identity: { mspId: 'Org1MSP', credentials: cert },
  signer: signers.newPrivateKeySigner(createPrivateKey(key)),
  evaluateOptions: deadline(5000), endorseOptions: deadline(15000),
  submitOptions: deadline(15000), commitStatusOptions: deadline(60000),
});
const contract = gateway.getNetwork('mychannel').getContract(chaincodeName);

// ---- strictly sequential processing: no overlapping batches ----
let chain = Promise.resolve(), pending = 0, completed = 0;
function enqueue(job) {
  pending++;
  chain = chain.then(job).catch((e) => console.error('job error', e)).finally(() => { pending--; if (!pipeline) completed++; });
}

// PIPELINE=1: do not wait for the commit of batch k before endorsing batch k+1.
// Overlapping batches read the same sensor keys, so a stale read shows up as MVCC_READ_CONFLICT.
const pipeline = process.env.PIPELINE === '1';
let inflight = 0;                                                // commits still awaited in pipeline mode

async function processBatch(period, readings, receivedMs) {
  const row = { period, count: readings.length, received_ms: receivedMs, endorse_start_ms: '', endorsed_ms: '',
    committed_ms: '', endorsement_ms: '', ordering_commit_ms: '', tx_id: '', valid: 0, status_code: '',
    block_number: '', error: '', submit_ms: '', status_ms: '' };
  const log = () => appendFile(METRICS, HEADER.map((k) => row[k]).join(',') + '\n');
  const fail = async (e) => {
    // gateway errors carry the per-peer cause (e.g. the chaincode's message) in e.details
    const details = (e?.details ?? []).map((d) => `${d.address ?? ''} ${d.mspId ?? ''}: ${d.message ?? ''}`).join(' | ');
    row.error = clean(`${e?.message ?? e} ${details}`);
    console.error(`period ${period} failed:`, row.error);
    await log();
  };
  let submitted, result, t0, t1, t1b;
  try {
    const proposal = contract.newProposal('ProcessBatch',
      { arguments: [JSON.stringify(readings), String(period)] });
    row.endorse_start_ms = Date.now(); t0 = performance.now();
    const tx = await proposal.endorse();                       // proposal send -> endorsed response
    t1 = performance.now(); row.endorsed_ms = Date.now();
    row.tx_id = tx.getTransactionId();
    result = JSON.parse(decode(tx.getResult()));
    row.endorsement_ms = (t1 - t0).toFixed(2);
    submitted = await tx.submit();                             // endorsed tx -> orderer
    t1b = performance.now(); row.submit_ms = (t1b - t1).toFixed(2);
  } catch (e) { await fail(e); return; }

  const finish = async () => {
    try {
      const status = await submitted.getStatus();              // wait for commit status
      const t2 = performance.now(); row.committed_ms = Date.now();
      row.ordering_commit_ms = (t2 - t1).toFixed(2);
      row.status_ms = (t2 - t1b).toFixed(2);
      row.valid = status.successful ? 1 : 0;
      row.status_code = CODES[status.code] ?? String(status.code);
      row.block_number = status.blockNumber.toString();
      await appendFile(RESULTS, JSON.stringify({ period, tx_id: row.tx_id, valid: row.valid, result }) + '\n');
      await log();
    } catch (e) { await fail(e); }
  };
  if (pipeline) { inflight++; finish().finally(() => { inflight--; completed++; }); }
  else { await finish(); }
}

// ---- latest-wins scheduler (default; set DROP_STALE=0 for strict first-in-first-out) ----
// While a batch is in flight (waiting for its commit), only the NEWEST waiting batch is kept; older waiting batches
// are dropped and logged with status_code DROPPED_STALE. The chaincode always works from the last committed state,
// so skipping periods is safe (period numbers only have to be unique). Not used together with PIPELINE=1.
const dropStale = !pipeline && process.env.DROP_STALE !== '0';
let latest = null, busy = false, dropped = 0;
async function logDropped(job) {
  dropped++;
  const row = { period: job.period, count: job.readings.length, received_ms: job.receivedMs, valid: 0, status_code: 'DROPPED_STALE' };
  await appendFile(METRICS, HEADER.map((k) => row[k] ?? '').join(',') + '\n');
}
function offer(job) {
  if (!busy) { run(job); return; }
  if (latest) logDropped(latest).catch(() => {});            // superseded by a newer batch
  latest = job;
}
async function run(job) {
  busy = true;
  try { await processBatch(job.period, job.readings, job.receivedMs); } catch (e) { console.error('job error', e); }
  busy = false;
  if (latest) { const next = latest; latest = null; run(next); }
}
// ---- end scheduler ----

// ---- HTTP interface ----
async function admin(name, args) {
  const bytes = await contract.submit(name, { arguments: args.map(String) });
  return decode(bytes);
}
const app = express(); app.use(express.json({ limit: '1mb' }));

app.post('/config', (req, res) => {
  const { alpha, h } = req.body || {};
  if (typeof alpha !== 'number' || typeof h !== 'number') return res.status(400).json({ error: 'numeric alpha and h required' });
  admin('InitializeReliabilityConfig', [alpha, h]).then(() => res.status(201).json({ initialized: true }))
    .catch((e) => res.status(409).json({ error: e.message }));
});
app.post('/sensors', (req, res) => {
  const { sensor_id, standard_deviation } = req.body || {};
  if (!sensor_id || typeof standard_deviation !== 'number') return res.status(400).json({ error: 'sensor_id and numeric standard_deviation required' });
  admin('RegisterSensor', [sensor_id, standard_deviation]).then(() => res.status(201).json({ registered: sensor_id }))
    .catch((e) => res.status(409).json({ error: e.message }));
});
app.post('/batch', (req, res) => {
  const { period, readings } = req.body || {};
  const ok = Number.isInteger(period) && period >= 0 && Array.isArray(readings) && readings.length > 0 &&
    readings.every((r) => r && typeof r.sensor_id === 'string' && typeof r.value === 'number' && typeof r.time_stamp === 'string');
  if (!ok) return res.status(400).json({ error: 'body must be {period:int, readings:[{sensor_id,value,time_stamp}]}' });
  const receivedMs = Date.now();
  if (dropStale) offer({ period, readings, receivedMs });
  else enqueue(() => processBatch(period, readings, receivedMs));
  res.status(202).json({ queued: true, pending });
});
app.get('/health', (_, res) => res.json({ pending: (dropStale ? (busy ? 1 : 0) + (latest ? 1 : 0) : pending) + inflight, completed, pipeline, dropStale, dropped, out_dir: outDir }));

const server = app.listen(port, () => console.log(`gateway on :${port}, writing to ${outDir}, pipeline=${pipeline}, dropStale=${dropStale}`));
process.on('SIGINT', () => { server.close(); gateway.close(); client.close(); process.exit(0); });
