//! PostgreSQL queries with owned SQL and numbered positional parameters.
//! Only application-authored SQL goes here; values always use PgArguments.
pub use sqlx::{postgres, Postgres, Row, Transaction};
use sqlx::{
    postgres::{PgArguments, PgQueryResult, PgRow},
    Arguments, Decode, Encode, Executor, Type,
};
use std::marker::PhantomData;

pub fn numbered(sql: &str) -> String {
    numbered_from(sql, 0)
}
fn numbered_from(sql: &str, start: usize) -> String {
    let mut output = String::with_capacity(sql.len() + 16);
    let mut quoted = false;
    let mut index = start;
    let mut chars = sql.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\'' {
            output.push(c);
            if quoted && chars.peek() == Some(&'\'') {
                output.push(chars.next().unwrap());
            } else {
                quoted = !quoted;
            }
        } else if c == '?' && !quoted {
            index += 1;
            output.push_str(&format!("${index}"));
        } else {
            output.push(c);
        }
    }
    output
}
pub struct Query {
    sql: String,
    args: PgArguments,
    error: Option<sqlx::error::BoxDynError>,
}
pub fn query(sql: &str) -> Query {
    Query {
        sql: numbered(sql),
        args: PgArguments::default(),
        error: None,
    }
}
impl Query {
    pub fn wrap(mut self, prefix: &str, suffix: &str) -> Self {
        // Prefixes contain no bindings; suffix arguments follow the already-bound
        // inner query. Keep all values parameterized when composing filtered SQL.
        self.sql = format!(
            "{prefix}{}{}",
            self.sql,
            numbered_from(suffix, self.args.len())
        );
        self
    }
    pub fn bind<'q, T>(mut self, value: T) -> Self
    where
        T: Encode<'q, Postgres> + Type<Postgres> + 'q,
    {
        if let Err(error) = self.args.add(value) {
            self.error = Some(error);
        }
        self
    }
    pub async fn execute<'c, E>(self, e: E) -> sqlx::Result<PgQueryResult>
    where
        E: Executor<'c, Database = Postgres>,
    {
        if let Some(error) = self.error {
            return Err(sqlx::Error::Encode(error));
        }
        sqlx::query_with(&self.sql, self.args).execute(e).await
    }
    pub async fn fetch_one<'c, E>(self, e: E) -> sqlx::Result<PgRow>
    where
        E: Executor<'c, Database = Postgres>,
    {
        if let Some(error) = self.error {
            return Err(sqlx::Error::Encode(error));
        }
        sqlx::query_with(&self.sql, self.args).fetch_one(e).await
    }
    pub async fn fetch_optional<'c, E>(self, e: E) -> sqlx::Result<Option<PgRow>>
    where
        E: Executor<'c, Database = Postgres>,
    {
        if let Some(error) = self.error {
            return Err(sqlx::Error::Encode(error));
        }
        sqlx::query_with(&self.sql, self.args)
            .fetch_optional(e)
            .await
    }
    pub async fn fetch_all<'c, E>(self, e: E) -> sqlx::Result<Vec<PgRow>>
    where
        E: Executor<'c, Database = Postgres>,
    {
        if let Some(error) = self.error {
            return Err(sqlx::Error::Encode(error));
        }
        sqlx::query_with(&self.sql, self.args).fetch_all(e).await
    }
}
pub struct Scalar<T> {
    query: Query,
    marker: PhantomData<T>,
}
pub fn query_scalar<T>(sql: &str) -> Scalar<T> {
    Scalar {
        query: query(sql),
        marker: PhantomData,
    }
}
impl<T> Scalar<T>
where
    T: for<'r> Decode<'r, Postgres> + Type<Postgres> + Send + Unpin,
{
    pub fn bind<'q, V>(mut self, value: V) -> Self
    where
        V: Encode<'q, Postgres> + Type<Postgres> + 'q,
    {
        self.query = self.query.bind(value);
        self
    }
    pub async fn fetch_one<'c, E>(self, e: E) -> sqlx::Result<T>
    where
        E: Executor<'c, Database = Postgres>,
    {
        self.query.fetch_one(e).await?.try_get(0)
    }
    pub async fn fetch_optional<'c, E>(self, e: E) -> sqlx::Result<Option<T>>
    where
        E: Executor<'c, Database = Postgres>,
    {
        self.query
            .fetch_optional(e)
            .await?
            .map(|r| r.try_get(0))
            .transpose()
    }
    pub async fn fetch_all<'c, E>(self, e: E) -> sqlx::Result<Vec<T>>
    where
        E: Executor<'c, Database = Postgres>,
    {
        self.query
            .fetch_all(e)
            .await?
            .iter()
            .map(|r| r.try_get(0))
            .collect()
    }
}
#[cfg(test)]
mod tests {
    #[test]
    fn parameters_do_not_replace_quoted_question_marks() {
        assert_eq!(
            super::numbered("SELECT '?', 'it''s ?', ?, ?"),
            "SELECT '?', 'it''s ?', $1, $2"
        );
    }
    #[test]
    fn composed_suffix_parameters_follow_inner_bindings() {
        let query = super::query("SELECT ? AS value")
            .bind(7_i64)
            .wrap(
                "WITH inner_query AS (",
                ") SELECT * FROM inner_query WHERE value>? AND '?'='?'",
            )
            .bind(3_i64);
        assert_eq!(query.sql, "WITH inner_query AS (SELECT $1 AS value) SELECT * FROM inner_query WHERE value>$2 AND '?'='?'");
    }
}
