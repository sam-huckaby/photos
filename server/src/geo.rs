//! Focused, independently implemented geographic operations. No PostGIS dependency.
use crate::{auth::Auth, db, App, Error, Result};
use axum::{
    extract::{Query, State},
    Json,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::Row;
pub const EARTH_RADIUS_M: f64 = 6_371_008.8;
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Coordinate {
    pub latitude: f64,
    pub longitude: f64,
}
impl Coordinate {
    pub fn new(latitude: f64, longitude: f64) -> Result<Self> {
        if !latitude.is_finite()
            || !longitude.is_finite()
            || !(-90.0..=90.0).contains(&latitude)
            || !(-180.0..=180.0).contains(&longitude)
        {
            return Err(Error::bad(
                "Coordinates must be finite latitude [-90,90], longitude [-180,180]",
            ));
        }
        Ok(Self {
            latitude,
            longitude: if longitude == 180.0 {
                -180.0
            } else {
                longitude
            },
        })
    }
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Bounds {
    pub west: f64,
    pub south: f64,
    pub east: f64,
    pub north: f64,
}
impl Bounds {
    pub fn validate(self) -> Result<Self> {
        Coordinate::new(self.south, self.west)?;
        Coordinate::new(self.north, self.east)?;
        if self.south > self.north {
            return Err(Error::bad("South must not exceed north"));
        }
        Ok(self)
    }
    pub fn contains(&self, p: Coordinate) -> bool {
        p.latitude >= self.south
            && p.latitude <= self.north
            && if self.west <= self.east {
                p.longitude >= self.west && p.longitude <= self.east
            } else {
                p.longitude >= self.west || p.longitude <= self.east
            }
    }
}
pub fn distance_m(a: Coordinate, b: Coordinate) -> f64 {
    let dlat = (b.latitude - a.latitude).to_radians();
    let dlon = (b.longitude - a.longitude).to_radians();
    let h = (dlat / 2.0).sin().powi(2)
        + a.latitude.to_radians().cos()
            * b.latitude.to_radians().cos()
            * (dlon / 2.0).sin().powi(2);
    2.0 * EARTH_RADIUS_M * h.clamp(0.0, 1.0).sqrt().asin()
}
pub fn radius_bounds(center: Coordinate, radius_m: f64) -> Result<Bounds> {
    if !radius_m.is_finite() || radius_m < 0.0 {
        return Err(Error::bad("Radius must be finite and nonnegative"));
    }
    let angle = (radius_m / EARTH_RADIUS_M).min(std::f64::consts::PI);
    let latitude = center.latitude.to_radians();
    let south = (latitude - angle).max(-std::f64::consts::FRAC_PI_2);
    let north = (latitude + angle).min(std::f64::consts::FRAC_PI_2);
    if south <= -std::f64::consts::FRAC_PI_2 || north >= std::f64::consts::FRAC_PI_2 {
        return Ok(Bounds {
            west: -180.0,
            east: 180.0,
            south: south.to_degrees(),
            north: north.to_degrees(),
        });
    }
    let delta = (angle.sin() / latitude.cos())
        .clamp(-1.0, 1.0)
        .asin()
        .to_degrees();
    let normalize = |v: f64| (v + 180.0).rem_euclid(360.0) - 180.0;
    Ok(Bounds {
        west: normalize(center.longitude - delta),
        east: normalize(center.longitude + delta),
        south: south.to_degrees(),
        north: north.to_degrees(),
    })
}
pub fn grid_cell(p: Coordinate, zoom: u8) -> (i64, i64) {
    let scale = 4.0 * 2f64.powi(zoom.min(20) as i32);
    let latitude = p.latitude.clamp(-85.05112878, 85.05112878).to_radians();
    (
        ((p.longitude + 180.0) / 360.0 * scale).floor() as i64,
        ((1.0 - (latitude.tan() + 1.0 / latitude.cos()).ln() / std::f64::consts::PI) / 2.0 * scale)
            .floor()
            .clamp(0.0, scale - 1.0) as i64,
    )
}
#[derive(Deserialize)]
pub struct MapQuery {
    pub library_id: String,
    pub album_id: Option<String>,
    pub west: f64,
    pub east: f64,
    pub south: f64,
    pub north: f64,
    #[serde(default = "default_zoom")]
    pub zoom: u8,
    pub cursor: Option<String>,
    pub limit: Option<i64>,
}
fn default_zoom() -> u8 {
    3
}
const PREDICATE:&str="a.library_id=? AND a.deleted_at IS NULL AND a.file_state='ready' AND a.current_version>0 AND a.latitude IS NOT NULL
 AND (?::text IS NULL OR EXISTS(SELECT 1 FROM album_assets WHERE asset_id=a.id AND album_id=?))
 AND a.latitude BETWEEN ? AND ? AND ((?<=? AND a.longitude BETWEEN ? AND ?) OR (?>? AND (a.longitude>=? OR a.longitude<=?)))";
fn candidates(a: &Auth, library: &str, album: Option<String>, b: Bounds, sql: String) -> db::Query {
    let album = a.album.clone().or(album);
    db::query(&sql)
        .bind(library)
        .bind(album.clone())
        .bind(album)
        .bind(b.south)
        .bind(b.north)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
}
/// Paginate every authorized asset inside the viewport, independently of cluster limits/zoom.
pub async fn viewport_assets(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<MapQuery>,
) -> Result<Json<Value>> {
    a.library(&app, &q.library_id, "read").await?;
    let b = Bounds {
        west: q.west,
        east: q.east,
        south: q.south,
        north: q.north,
    }
    .validate()?;
    let limit = q.limit.unwrap_or(50).clamp(1, 200);
    let total = candidates(
        &a,
        &q.library_id,
        q.album_id.clone(),
        b,
        format!("SELECT count(*) AS total FROM assets a WHERE {PREDICATE}"),
    )
    .fetch_one(&app.db)
    .await?
    .get::<i64, _>("total");
    let rows = candidates(&a, &q.library_id, q.album_id, b,
        format!("SELECT a.* FROM assets a WHERE {PREDICATE} AND (?::text IS NULL OR a.id>?) ORDER BY a.id LIMIT ?"))
        .bind(&q.cursor).bind(&q.cursor).bind(limit+1).fetch_all(&app.db).await?;
    let next = if rows.len() > limit as usize {
        Some(rows[limit as usize - 1].get::<String, _>("id"))
    } else {
        None
    };
    Ok(Json(
        json!({"items": rows.iter().take(limit as usize).map(crate::api::asset_json).collect::<Vec<_>>(),
        "total": total, "next_cursor": next, "bounds": b}),
    ))
}
pub async fn clusters(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<MapQuery>,
) -> Result<Json<Value>> {
    a.library(&app, &q.library_id, "read").await?;
    let b = Bounds {
        west: q.west,
        east: q.east,
        south: q.south,
        north: q.north,
    }
    .validate()?;
    if q.zoom > 20 {
        return Err(Error::bad("Zoom must be 0–20"));
    }
    let scale = 4.0 * 2f64.powi(q.zoom as i32);
    let sql=format!("SELECT floor((a.longitude+180.0)/360.0*{scale})::bigint AS x,
      floor((1.0-ln(tan(radians(greatest(-85.05112878,least(85.05112878,a.latitude))))+1.0/cos(radians(greatest(-85.05112878,least(85.05112878,a.latitude)))))/pi())/2.0*{scale})::bigint AS y,
      count(*) AS count,avg(a.latitude)::float8 AS latitude,
      degrees(atan2(avg(sin(radians(a.longitude))),avg(cos(radians(a.longitude)))))::float8 AS longitude,
      min(a.id) AS asset_id FROM assets a WHERE {PREDICATE} GROUP BY x,y ORDER BY count(*) DESC LIMIT 2001");
    let rows = candidates(&a, &q.library_id, q.album_id, b, sql)
        .fetch_all(&app.db)
        .await?;
    Ok(Json(
        json!({"bounds":b,"truncated":rows.len()>2000,"clusters":rows.iter().take(2000).map(|r|json!({
        "id":format!("{}:{}",r.get::<i64,_>("x"),r.get::<i64,_>("y")),"count":r.get::<i64,_>("count"),
        "latitude":r.get::<f64,_>("latitude"),"longitude":r.get::<f64,_>("longitude"),"asset_id":r.get::<String,_>("asset_id")
    })).collect::<Vec<_>>()}),
    ))
}
#[derive(Deserialize)]
pub struct Nearby {
    pub library_id: String,
    pub album_id: Option<String>,
    pub latitude: f64,
    pub longitude: f64,
    pub radius_m: f64,
    pub limit: Option<i64>,
    pub after_distance: Option<f64>,
    pub after_id: Option<String>,
}
pub async fn nearby(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<Nearby>,
) -> Result<Json<Value>> {
    a.library(&app, &q.library_id, "read").await?;
    let center = Coordinate::new(q.latitude, q.longitude)?;
    let b = radius_bounds(center, q.radius_m)?;
    if q.after_distance.is_some() != q.after_id.is_some()
        || q.after_distance.is_some_and(|v| !v.is_finite() || v < 0.0)
    {
        return Err(Error::bad("Invalid nearby cursor"));
    }
    let limit = q.limit.unwrap_or(100).clamp(1, 200);
    let sql=format!("SELECT * FROM (SELECT a.*,2.0*6371008.8*asin(sqrt(least(1.0,greatest(0.0,
      power(sin(radians(a.latitude-?)/2.0),2)+cos(radians(?))*cos(radians(a.latitude))*power(sin(radians(a.longitude-?)/2.0),2)))))::float8 AS distance_m
      FROM assets a WHERE {PREDICATE}) matches WHERE distance_m<=? AND (?::float8 IS NULL OR distance_m>? OR (distance_m=? AND id>?)) ORDER BY distance_m,id LIMIT ?");
    let album = a.album.clone().or(q.album_id);
    let rows = db::query(&sql)
        .bind(center.latitude)
        .bind(center.latitude)
        .bind(center.longitude)
        .bind(q.library_id)
        .bind(album.clone())
        .bind(album)
        .bind(b.south)
        .bind(b.north)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
        .bind(b.west)
        .bind(b.east)
        .bind(q.radius_m)
        .bind(q.after_distance)
        .bind(q.after_distance)
        .bind(q.after_distance)
        .bind(q.after_id)
        .bind(limit + 1)
        .fetch_all(&app.db)
        .await?;
    let next = if rows.len() > limit as usize {
        let row = &rows[limit as usize - 1];
        Some(json!({"distance_m":row.get::<f64,_>("distance_m"),"id":row.get::<String,_>("id")}))
    } else {
        None
    };
    Ok(Json(
        json!({"items":rows.iter().take(limit as usize).map(|r|{let mut asset=crate::api::asset_json(r);asset["distance_m"]=json!(r.get::<f64,_>("distance_m"));asset}).collect::<Vec<_>>(),"next_cursor":next,"model":"mean-earth-radius spherical distance"}),
    ))
}
#[cfg(test)]
mod tests {
    use super::*;
    fn p(lat: f64, lon: f64) -> Coordinate {
        Coordinate::new(lat, lon).unwrap()
    }
    #[test]
    fn known_distance_and_date_line() {
        assert!((distance_m(p(0., 0.), p(0., 1.)) - 111195.08).abs() < 1.);
        assert!(distance_m(p(0., 179.9), p(0., -179.9)) < 23000.);
        let bounds = radius_bounds(p(0., 179.9), 30000.).unwrap();
        assert!(bounds.west > bounds.east && bounds.contains(p(0., -179.9)));
    }
    #[test]
    fn poles_and_whole_world() {
        assert_eq!(radius_bounds(p(89.9, 10.), 50000.).unwrap().west, -180.);
        assert!(radius_bounds(p(20., 30.), 50_000_000.)
            .unwrap()
            .contains(p(-80., -170.)));
        assert!(grid_cell(p(90., 0.), 10).1 >= 0);
    }
    #[test]
    fn rejects_bad_inputs() {
        assert!(Coordinate::new(f64::NAN, 0.).is_err());
        assert!(Coordinate::new(91., 0.).is_err());
        assert!(radius_bounds(p(0., 0.), -1.).is_err());
        assert!(Bounds {
            west: 0.,
            east: 10.,
            south: 50.,
            north: 10.
        }
        .validate()
        .is_err());
    }
}
