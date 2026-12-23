import { Tag } from 'antd';
import { signupSourceLabel, type SignupOrigin } from '../utils/signupSource';

export default function SignupSourceTag({ origin }: { origin?: SignupOrigin | null }) {
  const source = origin?.signup_source;
  return <Tag color={source ? 'blue' : 'default'}>{signupSourceLabel(source)}</Tag>;
}
