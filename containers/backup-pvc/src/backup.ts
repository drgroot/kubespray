import { execFile } from 'child_process';
import fs from 'fs';
import fse from 'fs-extra';
import { tmpdir } from 'os';
import path from 'path';
import { promisify } from 'util';
import {
  getTargetFile,
  tempBackupLocation,
  TEMP_LOCATION,
} from './lib/config';
import { mkdir } from './restore';

const execFileAsync = promisify(execFile);

const sqlite = async (operation: string, ...args: string[]) => {
  const failure = new Error(`SQLite ${operation} failed`);
  const { stdout, stderr } = await execFileAsync('sqlite3', ['-batch', '-bail', '-init', '/dev/null', ...args])
    .catch(() => { throw failure; });
  if (stderr.trim()) {
    throw failure;
  }
  return stdout.trim();
};

const requireCommittedDump = (dump: string) => {
  // SQLite can write a rollback into the dump and still exit successfully.
  const fd = fs.openSync(dump, 'r');
  try {
    const size = fs.fstatSync(fd).size;
    const tail = Buffer.alloc(Math.min(size, 64));
    fs.readSync(fd, tail, 0, tail.length, size - tail.length);
    if (!tail.toString().trimEnd().endsWith('\nCOMMIT;')) {
      throw new Error('SQLite dump did not end with COMMIT');
    }
  } finally {
    fs.closeSync(fd);
  }
};

export const backupFile = (source: string) => {
  mkdir(getTargetFile(source));
  fs.copyFileSync(
    source,
    getTargetFile(source),
  );

  return Promise.resolve(true);
};

export const backupSqlite = async (source: string) => {
  const scratch = fs.mkdtempSync(path.join(tmpdir(), 'backup-sqlite-'));
  const dump = path.join(scratch, 'sqlite.dump');
  const database = path.join(scratch, 'verify.db');

  try {
    await sqlite('dump', '-readonly', path.resolve(source), `.output ${JSON.stringify(dump)}`, '.dump');
    requireCommittedDump(dump);
    await sqlite('scratch import', database, `.read ${JSON.stringify(dump)}`);
    if (await sqlite('integrity check', '-readonly', database, 'PRAGMA integrity_check(1)') !== 'ok') {
      throw new Error('Restored SQLite dump failed its integrity check');
    }

    const schema = await sqlite('table listing', '-readonly', '-json', database,
      "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT GLOB 'sqlite_*'");
    const tables: { name: string }[] = schema ? JSON.parse(schema) : [];
    if (tables.length === 0) {
      throw new Error('Restored SQLite dump has no user tables');
    }

    for (const { name } of tables) {
      const table = name.replace(/"/g, '""');
      if (await sqlite('row check', '-readonly', database, `SELECT 1 FROM main."${table}" LIMIT 1`) === '1') {
        const target = getTargetFile(source);
        mkdir(target);
        fs.copyFileSync(dump, target);
        return;
      }
    }
    throw new Error('Restored SQLite dump has no rows in any user table');
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
};

export const backupFolder = (source: string) => {
  const folder = path.dirname(source);
  mkdir(getTargetFile(folder));

  return Promise.resolve(fse.copySync(source, getTargetFile(source)));
};

export const backup = async () => {
  const scratch = fs.mkdtempSync(path.join(path.dirname(tempBackupLocation), 'backup-archive-'));
  const archive = path.join(scratch, 'backup.tar.gz');
  try {
    await execFileAsync('tar', ['-czf', archive, '-C', TEMP_LOCATION, '.']);
    fs.renameSync(archive, tempBackupLocation);
    fs.rmSync(TEMP_LOCATION, { recursive: true, force: true });
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
};
