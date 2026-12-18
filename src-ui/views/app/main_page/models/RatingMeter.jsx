import styles from "./RatingMeter.module.scss";

export const RatingMeter = ({ label, value, max }) => (
    <span className={styles.meter} role="img" aria-label={`${label} ${value} of ${max}`} title={`${label} ${value}/${max}`}>
        <span className={styles.label}>{label}</span>
        <span className={styles.bars} aria-hidden="true">
            {Array.from({ length: max }, (_, index) => (
                <span key={index} className={styles.bar} data-on={index < value} />
            ))}
        </span>
    </span>
);
