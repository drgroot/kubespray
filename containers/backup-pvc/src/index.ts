import fs from 'fs';
import path from 'path';
import express from 'express';
import { backup } from './backup';
import { backupName, SEPERATOR, tempBackupLocation, TEMP_LOCATION } from './lib/config';
import methods from './methods';
import { restore, mkdir } from './restore';

const triggerRestore = () => restore()
  .then(async () => {
    for (const [items, methodObj] of Object.entries(methods)) {
      for (const item of items.split(SEPERATOR)) {
        if (item) {
          // eslint-disable-next-line no-await-in-loop
          await methodObj.restore(item);
        }
      }
    }
  });

const createBackup = async () => {
  for (const [items, methodObj] of Object.entries(methods)) {
    for (const item of items.split(SEPERATOR)) {
      if (item) {
        // eslint-disable-next-line no-await-in-loop
        await methodObj.backup(item);
      }
    }
  }

  await backup();
};

let backupInProgress: Promise<void> | undefined;
const triggerBackup = () => {
  backupInProgress ??= createBackup().finally(() => { backupInProgress = undefined; });
  return backupInProgress;
};

const app = express();

app.get('/restore', async (_req, res) => {
  if (!fs.existsSync(tempBackupLocation)) {
    await triggerBackup();
  }

  console.log('renaming backup');
  fs.renameSync(tempBackupLocation, backupName);

  console.log('triggering restore');
  mkdir(path.join(TEMP_LOCATION, 'data'));
  await triggerRestore();

  res.send('OK');
});

app.get('/', (_req, res) => {
  const abortDownload = (error: unknown) => {
    console.error('Backup download failed:', error);
    // The backup client uses curl -o without --fail and would save an HTTP error body.
    res.destroy();
  };

  triggerBackup().then(() => {
    res.sendFile(tempBackupLocation, (error) => {
      if (error) abortDownload(error);
    });
  }).catch(abortDownload);
});

const start = () => app.listen(parseInt(process.env.PORT || '3000', 10));

if (require.main === module) {
  if (process.env.METHOD === 'SERVER' || process.env.SERVER) {
    start();
  } else {
    triggerRestore()
      .then(() => { process.exit(); });
  }
}

export default start;
