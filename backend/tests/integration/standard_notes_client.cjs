// Disposable Standard Notes Protocol 004 client. Keys and records travel only over pipes.
global.self = global
global.window = global
const assert = require('node:assert/strict')
const fs = require('node:fs')

async function exercise({ password, backup }) {
  await require('libsodium-wrappers').ready
  const sn = require('@standardnotes/snjs')
  const crypto = new (require('@standardnotes/sncrypto-web').SNWebCrypto)()
  await crypto.initialize()
  sn.UuidGenerator.SetGenerator(() => crypto.generateUUID())
  const operator = new sn.SNProtocolOperator004(crypto)
  const text = 'Review the signed proposal'
  const original = Buffer.from('Proposal approved\n')
  const payload = (uuid, content_type, content) =>
    new sn.DecryptedPayload({ uuid, content_type, content, ...sn.PayloadTimestampDefaults() })

  if (!backup) {
    const root = await operator.createRootKey(
      'owner@example.invalid', password, sn.KeyParamsOrigination.Registration
    )
    const key = await operator.createItemsKey()
    const file = { remoteIdentifier: crypto.generateUUID(), key: crypto.generateRandomKey(256) }
    const writer = new sn.FileEncryptor(file, crypto)
    file.encryptionHeader = writer.initializeHeader()
    const linked = payload(crypto.generateUUID(), 'SN|File', {
      ...file, name: 'approval.txt', mimeType: 'text/plain', size: original.length, references: []
    })
    const note = payload(crypto.generateUUID(), 'Note', {
      title: 'Proposal', text, references: [{ uuid: linked.uuid, content_type: 'SN|File' }]
    })
    return {
      params: root.keyParams.getPortableValue(),
      items: [
        await operator.generateEncryptedParameters(key.payload, root),
        await operator.generateEncryptedParameters(note, key),
        await operator.generateEncryptedParameters(linked, key)
      ],
      path: file.remoteIdentifier,
      bytes: Buffer.from(writer.pushBytes(original, true)).toString('base64')
    }
  }

  const root = await operator.computeRootKey(password, sn.CreateAnyKeyParams(backup.params))
  const item = type => backup.items.find(i => i.content_type === type)
  const encryptedKey = item('SN|ItemsKey')
  const opened = await operator.generateDecryptedParameters(encryptedKey, root)
  const key = new sn.SNItemsKey(payload(opened.uuid, 'SN|ItemsKey', opened.content))
  const note = await operator.generateDecryptedParameters(item('Note'), key)
  assert.equal(note.content.text, text)
  const linked = await operator.generateDecryptedParameters(item('SN|File'), key)
  assert.equal(note.content.references[0].uuid, linked.uuid)
  assert.equal(linked.content.remoteIdentifier, backup.path)
  const reader = new sn.FileDecryptor(linked.content, crypto)
  const result = reader.decryptBytes(Buffer.from(backup.bytes, 'base64'))
  assert(result.isFinalChunk)
  assert(original.equals(result.decryptedBytes))
  return 'verified'
}

exercise(JSON.parse(fs.readFileSync(0, 'utf8')))
  .then(value => process.stdout.write(JSON.stringify(value)))
  .catch(() => { process.exitCode = 1 })
