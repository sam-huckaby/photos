package family.huckaby.photos

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.content.ContentValues
import org.json.JSONObject

class UploadLedger(context: Context) : SQLiteOpenHelper(context, "upload-ledger.sqlite", null, 1) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE items(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL)")
    }
    override fun onUpgrade(db: SQLiteDatabase, old: Int, new: Int) { error("Unsupported ledger migration") }
    fun get(id: String): JSONObject? = readableDatabase.rawQuery("SELECT data FROM items WHERE id=?", arrayOf(id)).use {
        if (it.moveToFirst()) JSONObject(it.getString(0)) else null
    }
    fun save(item: JSONObject) {
        val values = ContentValues().apply {
            put("id", item.getString("id")); put("fingerprint", item.getString("fingerprint"))
            put("state", item.getString("state")); put("data", item.toString())
        }
        writableDatabase.insertWithOnConflict("items", null, values, SQLiteDatabase.CONFLICT_REPLACE)
    }
    fun items(): List<JSONObject> = readableDatabase.rawQuery("SELECT data FROM items ORDER BY id", null).use {
        buildList { while (it.moveToNext()) add(JSONObject(it.getString(0))) }
    }
    fun count(): Int = readableDatabase.rawQuery("SELECT COUNT(*) FROM items", null).use { it.moveToFirst(); it.getInt(0) }
}
