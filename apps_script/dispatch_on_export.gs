// Dispatches generate.yaml when a newer Health Connect export zip lands in Drive.
// Script Properties: HC_EXPORT_FOLDER_ID, GITHUB_PAT (fine-grained, this repo only, Actions: write).
// Trigger: time-driven, checkExport, every 10 minutes.

const DISPATCH_URL =
  'https://api.github.com/repos/ha5la/ha5la.github.io/actions/workflows/generate.yaml/dispatches';

function checkExport() {
  const props = PropertiesService.getScriptProperties();
  const files = DriveApp.getFolderById(props.getProperty('HC_EXPORT_FOLDER_ID')).getFiles();
  let latest = 0;
  while (files.hasNext()) {
    const file = files.next();
    if (file.getName().includes('.zip')) latest = Math.max(latest, file.getLastUpdated().getTime());
  }
  if (latest <= Number(props.getProperty('LAST_DISPATCHED_EXPORT') || 0)) return;

  UrlFetchApp.fetch(DISPATCH_URL, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: 'Bearer ' + props.getProperty('GITHUB_PAT'),
      Accept: 'application/vnd.github+json',
    },
    payload: JSON.stringify({ ref: 'master' }),
  });
  props.setProperty('LAST_DISPATCHED_EXPORT', String(latest));
}
