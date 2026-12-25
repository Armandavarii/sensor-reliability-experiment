// Controller: an Org2 peer client that observes committed BatchProcessed events.
// Start this BEFORE the gateway/simulator. Env: OUT_DIR (run directory), FABRIC_SAMPLES, CHAINCODE.
import * as grpc from '@grpc/grpc-js';
import { connect, signers } from '@hyperledger/fabric-gateway';
import { readFile, readdir, mkdir, appendFile, writeFile, access } from 'node:fs/promises';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createPrivateKey } from 'node:crypto';

const here = dirname(fileURLToPath(import.meta.url));
const samples = process.env.FABRIC_SAMPLES || resolve(here, '..', '..');
const outDir = resolve(process.env.OUT_DIR || resolve(here, '..', 'runs', 'default'));
const chaincodeName = process.env.CHAINCODE || 'sensor';
const COMMITS = `${outDir}/commits.csv`;

await mkdir(outDir, { recursive: true });
try { await access(COMMITS); console.error(`${COMMITS} already exists. Use a new OUT_DIR for each run.`); process.exit(1); } catch { /* ok */ }
await writeFile(COMMITS, 'period,controller_tx_id,controller_block,controller_received_ms\n');

const org = `${samples}/test-network/organizations/peerOrganizations/org2.example.com`;
const first = async (d) => readFile(`${d}/${(await readdir(d))[0]}`);
const cert = await first(`${org}/users/User1@org2.example.com/msp/signcerts`);
const key = await first(`${org}/users/User1@org2.example.com/msp/keystore`);
const tls = await readFile(`${org}/peers/peer0.org2.example.com/tls/ca.crt`);
const client = new grpc.Client('localhost:9051', grpc.credentials.createSsl(tls),
  { 'grpc.ssl_target_name_override': 'peer0.org2.example.com' });
const gateway = connect({ client, identity: { mspId: 'Org2MSP', credentials: cert },
  signer: signers.newPrivateKeySigner(createPrivateKey(key)) });
const network = gateway.getNetwork('mychannel');

process.on('SIGINT', () => { gateway.close(); client.close(); process.exit(0); });
console.log(`controller (Org2 peer) listening; writing to ${COMMITS}`);

const events = await network.getChaincodeEvents(chaincodeName);
for await (const event of events) {
  const receivedMs = Date.now();                       // taken as soon as the event is delivered
  if (event.eventName !== 'BatchProcessed') continue;
  const payload = JSON.parse(new TextDecoder().decode(event.payload));
  const row = `${payload.period_number},${event.transactionId},${event.blockNumber},${receivedMs}\n`;
  await appendFile(COMMITS, row);
  console.log('controller received', row.trim());
}
