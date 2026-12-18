KL Inventaris - shared NAS deployment

This project serves the app and its shared SQLite database from one container.
The database is stored in the project's data folder and is not served as a file.

Before creating the Container Manager project:
1. Copy all files from this folder into /docker/KL-Inventaris using File Station.
2. Make a copy of .env.example named .env. Set three different private passwords
   of at least 14 characters for Raka, Doni, and Arga. Do not use the example
   placeholder values.
3. Keep the .env file private. Do not send it to anyone or publish it.
4. In Container Manager, create a Project with path /docker/KL-Inventaris and
   upload this folder's docker-compose.yml.
5. The first build downloads the Python base image, so the NAS needs internet
   access. After the project starts, open http://NAS-IP:8080.

The first launch initializes the shared database with the app's initial data.
To preserve existing records, export a JSON backup from the current app, open
the new shared app, then use Restore to import that backup before making new
changes. Other devices use the same NAS address and each person's own account;
refresh the page to load changes made by another device.

Each person signs in with their own account and password. The app records the
account, time, and summary of changes to staff, goods, stock transactions,
assets, Restore, and Reset in Riwayat Perubahan. Existing database records are
preserved when the app files are updated, but earlier actions cannot be
attributed retroactively. Keep port 8080 on the office LAN only; do not expose
it directly to the internet. Back up the project's data folder regularly
through Synology's backup tools.

Use Scan Barang / Aset to scan one unit at a time for stock-in or stock-out.
When assigning an inventory asset to a staff member, choose the item from the
available-stock dropdown by asset category, select its location and quantity,
then save. Kategori Aset is separate from the general Kategori Barang field in
Master Barang. Choose a Kategori Aset for each loanable product and use Kelola
to add, rename, or remove categories. Existing products are categorized from
their names when possible; confirm their Kategori Aset in Master Barang.
Stock is reduced by the assigned quantity, and the app creates a unique asset
barcode for each unit. Download its PNG label from Riwayat Aset and print it
with the label printer.
At Pusat, scan the asset label to open its return-condition confirmation and
record the returned unit back into stock when its condition allows.

The interface also adapts to phone screens. Use the same NAS address while
connected to the office Wi-Fi. Mobile browsers generally require HTTPS to grant
camera access; over HTTP, use a USB/Bluetooth barcode scanner instead.

If two devices edit at the same time, a stale device receives a conflict warning
instead of silently overwriting the newer server data. Reload the page before
continuing after that warning.

Updating an existing NAS deployment:
1. Keep the existing .env file and data folder; do not replace or delete them.
2. Copy the updated application files and docker-compose.yml over the old files.
3. Keep the existing .env values; this update does not require new passwords or
   environment variables.
4. Rebuild and restart the Container Manager project. The new image tag forces
   the updated app to be built; the existing SQLite database remains in the
   data volume.
